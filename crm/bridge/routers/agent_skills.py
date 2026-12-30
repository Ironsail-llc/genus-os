"""Read and edit the acting tenant's skill registry through its own engine."""

from __future__ import annotations

import asyncio
from typing import Any

from deps import get_tenant_id
from fastapi import APIRouter, HTTPException, Request, Response

from robothor.engine.manifest_store import ManifestError
from robothor.engine.operator_skills import SkillEdit, safe_name  # noqa: TC001 - FastAPI
from routers import agent_manifests as manifests
from routers._audit import audited
from routers._engine_client import DEFAULT_TIMEOUT_SECONDS, engine_request
from routers._operator import check_editor_assignment, require_tenant_admin

router = APIRouter(tags=["agent-manifests"])
EVENT = "helm.agent_manifest.skill"


def _path(response: Response, agent_id: str, name: str | None = None) -> str:
    response.headers["Cache-Control"] = "no-store"
    action = "skills"
    if name is not None:
        try:
            action += "/" + safe_name(name)
        except ManifestError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
    return manifests._engine_path(manifests._safe_id(agent_id), action)


async def _forward(
    request: Request,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    await check_editor_assignment(request)
    status, body = await engine_request(
        method, path, tenant=get_tenant_id(request), json=payload, timeout=timeout
    )
    if status == 403:
        raise HTTPException(403, "Access to this skill was denied.")
    if isinstance(body, dict):
        if status == 200:
            return body
        if status in {404, 409, 422, 423, 503} and isinstance(body.get("detail"), str):
            raise HTTPException(status, body["detail"])
    raise HTTPException(502, "The skill editor did not answer.")


@router.get("/api/agent-manifests/{agent_id}/skills")
async def list_skills(request: Request, response: Response, agent_id: str) -> Any:
    require_tenant_admin(request)
    return await _forward(request, "GET", _path(response, agent_id))


@router.get("/api/agent-manifests/{agent_id}/skills/{name}")
async def get_skill(request: Request, response: Response, agent_id: str, name: str) -> Any:
    require_tenant_admin(request)
    return await _forward(request, "GET", _path(response, agent_id, name))


@router.get("/api/agent-manifests/{agent_id}/skills/{name}/history")
async def skill_history(request: Request, response: Response, agent_id: str, name: str) -> Any:
    require_tenant_admin(request)
    return await _forward(request, "GET", _path(response, agent_id, name) + "/history")


@router.put("/api/agent-manifests/{agent_id}/skills/{name}")
async def put_skill(
    request: Request, response: Response, agent_id: str, name: str, body: SkillEdit
) -> Any:
    operator = require_tenant_admin(request)
    path = _path(response, agent_id, name)
    payload = {**body.model_dump(), "actor": operator.removeprefix("operator:")}
    details = {"agent_id": agent_id, "skill": name, "restored_from": body.restored_from}
    try:
        result = await _forward(
            request, "PUT", path, payload, timeout=manifests.WRITE_TIMEOUT_SECONDS
        )
    except HTTPException as exc:
        if exc.status_code == 409:
            raise
        await asyncio.to_thread(
            audited,
            request,
            EVENT,
            action=agent_id,
            status="denied" if exc.status_code == 403 else "error",
            **details,
        )
        raise
    await asyncio.to_thread(audited, request, EVENT, action=agent_id, **details)
    return result
