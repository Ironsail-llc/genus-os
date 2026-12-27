"""The agent builder's access to the operator's skill editor."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from robothor.engine import operator_skills as editor
from robothor.engine.admin_remote_tools import is_bridge
from robothor.engine.auth import request_context
from robothor.engine.manifest_store import ManifestError
from robothor.engine.operator_instructions import pinned


def add_routes(router: APIRouter, scheduler: Any) -> None:
    async def call(request: Request, fn: Any, *args: Any) -> dict[str, Any]:
        if not is_bridge(request_context(request)):
            raise HTTPException(403, "The skill editor requires a verified operator.")
        try:
            result: dict[str, Any] = await asyncio.to_thread(fn, *args)
            return result
        except ManifestError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(503, "The skill store is unavailable.") from exc

    @router.get("/{agent_id}/skills")
    async def catalog(request: Request, agent_id: str) -> dict[str, Any]:
        result = await call(request, editor.catalog, agent_id)
        return {**result, "pinned": pinned(scheduler, agent_id)}

    @router.get("/{agent_id}/skills/{name}")
    async def read(request: Request, agent_id: str, name: str) -> dict[str, Any]:
        return await call(request, editor.read, agent_id, name)

    @router.get("/{agent_id}/skills/{name}/history")
    async def history(request: Request, agent_id: str, name: str) -> dict[str, Any]:
        return await call(request, editor.history, agent_id, name)

    @router.put("/{agent_id}/skills/{name}")
    async def save(
        request: Request, agent_id: str, name: str, body: editor.SkillWrite
    ) -> dict[str, Any]:
        return await call(request, editor.save, agent_id, name, body)
