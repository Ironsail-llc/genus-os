"""Pause, resume, run, reschedule and edit a workflow from the page.

The workflows, their schedules and their texts live in the acting tenant's engine
(``robothor/engine/admin_workflows.py``), which decides again whether the person
may. This is the front door to it, like ``agent_manifests.py`` and through its
helpers: only an owner or admin, the id checked before it is part of an engine
URL, the signed-in person named to the engine (the browser cannot name someone
else), and every change audited with identifiers only, never a workflow's text.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StrictStr

from robothor.engine.manifest_store import ManifestError
from robothor.engine.workflow_edits import safe_id
from routers import agent_manifests as manifests
from routers import agent_operator_instructions as instructions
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


class TextSeen(BaseModel):
    #: Which text the person had before them. The engine refuses the change when
    #: another one is in force by now.
    read_stamp: StrictStr


class TextBody(TextSeen):
    text: StrictStr


class RestoreBody(TextSeen):
    version: StrictStr


def _engine_path(workflow_id: str, action: str) -> str:
    try:
        return f"{_ENGINE}/{safe_id(workflow_id)}/{action}"
    except ManifestError as error:
        raise HTTPException(error.status_code, error.detail) from error


async def _read(request: Request, workflow_id: str, action: str) -> dict[str, Any]:
    path = _engine_path(workflow_id, action)
    found: dict[str, Any] = await manifests._forward(request, "GET", path)
    return found


async def _change(
    request: Request,
    event: str,
    workflow_id: str,
    method: str,
    action: str,
    body: BaseModel | None = None,
    **details: str | int,
) -> dict[str, Any]:
    """Have the engine make the change for the signed-in person, and audit it.

    ``body`` goes to the engine, ``details`` into the audit row: a workflow's text
    is only ever in the first. A lost answer is audited as an error, because the
    change may have been made. A refusal is not audited: nothing changed.
    """
    path = _engine_path(workflow_id, action)
    auth = request.state.auth
    asked = {**(body.model_dump() if body else {}), "requested_by": auth.user_id}
    if auth.is_acting:
        asked["acting_from"] = auth.home_tenant_id
    try:
        result: dict[str, Any] = await manifests._forward(
            request, method, path, asked, timeout=manifests.WRITE_TIMEOUT_SECONDS
        )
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
        request, "workflow.reschedule", workflow_id, "PUT", "schedule", body, **body.model_dump()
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
        body,
        **body.model_dump(),
    )


@router.get("/{workflow_id}/text")
async def text(workflow_id: str, request: Request) -> dict[str, Any]:
    """The text in force, the shipped one, and what to know about them."""
    require_tenant_admin(request)
    return await _read(request, workflow_id, "text")


@router.put("/{workflow_id}/text")
async def edit(workflow_id: str, body: TextBody, request: Request) -> dict[str, Any]:
    require_tenant_admin(request)
    return await _change(
        request, "workflow.edit", workflow_id, "PUT", "text", body, chars=len(body.text)
    )


@router.delete("/{workflow_id}/text")
async def use_shipped(workflow_id: str, body: TextSeen, request: Request) -> dict[str, Any]:
    """Take the edit away, so that the shipped version runs again."""
    require_tenant_admin(request)
    return await _change(request, "workflow.use_shipped", workflow_id, "DELETE", "text", body)


@router.post("/{workflow_id}/text/restore")
async def restore(workflow_id: str, body: RestoreBody, request: Request) -> dict[str, Any]:
    """Put an earlier version in force again."""
    require_tenant_admin(request)
    version = instructions._stamp(body.version)
    return await _change(
        request, "workflow.restore", workflow_id, "POST", "text/restore", body, version=version
    )


@router.get("/{workflow_id}/text/history")
async def history(workflow_id: str, request: Request) -> dict[str, Any]:
    """The versions that are kept, newest first."""
    require_tenant_admin(request)
    return await _read(request, workflow_id, "text/history")


@router.get("/{workflow_id}/text/history/{stamp}")
async def one_version(workflow_id: str, stamp: str, request: Request) -> dict[str, Any]:
    """One kept version with its text, to compare with the one in force."""
    require_tenant_admin(request)
    return await _read(request, workflow_id, f"text/history/{instructions._stamp(stamp)}")
