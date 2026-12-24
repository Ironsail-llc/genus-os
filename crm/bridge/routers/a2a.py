"""Tenant-scoped, read-only Bridge API for inspecting A2A v1.0 tasks, messages, and artifacts."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from deps import get_tenant_id
from fastapi import APIRouter, HTTPException, Request, Response

from robothor.a2a import store as a2a_store
from routers._operator import require_tenant_admin

if TYPE_CHECKING:
    from robothor.a2a.models import Task

router = APIRouter(prefix="/api/a2a/v1", tags=["a2a"])

_MAX_LIMIT = 200


def _list_tasks(**kwargs: Any) -> list[Task]:
    return a2a_store.list_tasks(**kwargs)


def _get_task(task_id: str, tenant_id: str) -> Task | None:
    return a2a_store.get_task(task_id, tenant_id=tenant_id)


@router.get("/tasks")
def list_a2a_tasks(
    request: Request,
    agent_id: str | None = None,
    state: str | None = None,
    context_id: str | None = None,
    correlation_id: str | None = None,
    direction: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    require_tenant_admin(request)
    tasks = _list_tasks(
        tenant_id=get_tenant_id(request),
        agent_id=agent_id,
        state=state,
        context_id=context_id,
        correlation_id=correlation_id,
        direction=direction,
        limit=max(1, min(limit, _MAX_LIMIT)),
        offset=max(0, offset),
    )
    return {"tasks": [t.to_wire_dict() for t in tasks]}


@router.get("/tasks/{task_id}")
def get_a2a_task(task_id: str, request: Request, response: Response) -> dict[str, Any]:
    require_tenant_admin(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        uuid.UUID(task_id)
    except ValueError:
        raise HTTPException(
            status_code=404, detail="unknown task", headers={"Cache-Control": "no-store"}
        ) from None
    task = _get_task(task_id, get_tenant_id(request))
    if task is None:
        raise HTTPException(
            status_code=404, detail="unknown task", headers={"Cache-Control": "no-store"}
        )
    return task.to_wire_dict()
