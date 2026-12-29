"""An agent's standing instructions from the operator — read, save, history.

The operator's own fragment for an agent (``brain/agents/<id>.d/operator.md``),
appended to the agent's prompt after the instruction file it ships with, so an
operator can steer a plugin's agent without editing the plugin's file. The file
and its history are the engine's (``robothor/engine/operator_instructions.py``,
under ``/api/admin/agent-manifests/{id}/operator-instructions``); this router is
the front door, the same as ``agent_manifests.py`` and through its helpers:

* ``require_tenant_admin`` on every route, GETs included;
* the id (and a version stamp) validated here before it becomes part of an
  engine URL;
* every call to the ACTING tenant's engine;
* the save carries the signed-in operator as ``actor`` — the browser cannot
  name someone else — and is audited with identifiers only: the character
  count and, for a restore, the stamp it restored. Never the text.

Its own module rather than more lines in ``agent_manifests.py``, which the
module-size ratchet holds at its current size.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from robothor.engine.manifest_store import ManifestError
from robothor.engine.operator_files import REPAIR_PREFIX
from robothor.engine.operator_instructions import OperatorTextRequest  # noqa: TC001 - FastAPI
from robothor.engine.text_history import safe_stamp
from routers import agent_manifests as manifests
from routers._audit import audited
from routers._operator import check_editor_assignment, require_tenant_admin

router = APIRouter(tags=["agent-manifests"])

EVENT = "helm.agent_manifest.operator_instructions"
_ACTION = "operator-instructions"


def _stamp(stamp: str) -> str:
    try:
        return safe_stamp(stamp)
    except ManifestError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error


@router.get("/api/agent-manifests/{agent_id}/operator-instructions")
async def get_operator_instructions(agent_id: str, request: Request) -> dict[str, Any]:
    """The agent's standing instructions, and when they were last saved."""
    require_tenant_admin(request)
    await check_editor_assignment(request)
    path = manifests._engine_path(manifests._safe_id(agent_id), _ACTION)
    result: dict[str, Any] = await manifests._forward(request, "GET", path)
    if result.get("readable") is False:
        # The page has no text to compare. Direct repair is an engine control operation.
        return {**result, "read_stamp": ""}
    return result


@router.put("/api/agent-manifests/{agent_id}/operator-instructions")
async def put_operator_instructions(
    agent_id: str, body: OperatorTextRequest, request: Request
) -> dict[str, Any]:
    """Save them. A restore is this, with the stamp it restored. A 409: somebody
    else saved since the page read them."""
    operator = require_tenant_admin(request)
    await check_editor_assignment(request)
    agent_id = manifests._safe_id(agent_id)
    if body.read_stamp.startswith(REPAIR_PREFIX):
        raise HTTPException(status_code=422, detail="Cannot save unreadable instructions here.")
    restored = _stamp(body.restored_from) if body.restored_from is not None else None
    details: dict[str, Any] = {"chars": len(body.text), "restored_from": restored}
    payload: dict[str, Any] = {
        "text": body.text,
        "read_stamp": body.read_stamp,
        "actor": operator.removeprefix("operator:"),
    }
    if restored is not None:
        payload["restored_from"] = restored
    path = manifests._engine_path(agent_id, _ACTION)
    result = await manifests._forward_write(
        request, EVENT, agent_id, "PUT", path, payload, **details
    )
    audited(request, EVENT, action=agent_id, agent_id=agent_id, **details)
    return result


@router.get("/api/agent-manifests/{agent_id}/operator-instructions/history")
async def operator_instructions_history(agent_id: str, request: Request) -> dict[str, Any]:
    """Every kept version, newest first: who saved it and when."""
    require_tenant_admin(request)
    await check_editor_assignment(request)
    path = manifests._engine_path(manifests._safe_id(agent_id), f"{_ACTION}/history")
    result: dict[str, Any] = await manifests._forward(request, "GET", path)
    return result


@router.get("/api/agent-manifests/{agent_id}/operator-instructions/history/{stamp}")
async def operator_instructions_version(
    agent_id: str, stamp: str, request: Request
) -> dict[str, Any]:
    """One kept version's text, to compare with the current one or restore."""
    require_tenant_admin(request)
    await check_editor_assignment(request)
    agent_id = manifests._safe_id(agent_id)
    path = manifests._engine_path(agent_id, f"{_ACTION}/history/{_stamp(stamp)}")
    result: dict[str, Any] = await manifests._forward(request, "GET", path)
    return result
