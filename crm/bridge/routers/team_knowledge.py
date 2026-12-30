"""Owner/admin access to the acting tenant's team knowledge, separate from personal memory."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from deps import get_tenant_id
from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from routers._audit import audited
from routers._engine_client import engine_request
from routers._operator import check_editor_assignment, require_tenant_admin

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])
Version = Annotated[int, Field(gt=0, strict=True)]


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    reason: str = Field(min_length=1, max_length=200)


class SearchPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    query: str = Field(min_length=1, max_length=200, pattern=r"^[^\x00]+$")


class NewEntry(Change):
    title: str = Field(min_length=1, max_length=80)
    body: str = Field(min_length=1, max_length=3000)
    staff_only: bool


class Edit(NewEntry):
    expected_version: Version


class Removal(Change):
    expected_version: Version


class Restore(Removal):
    version: Version


async def _forward(request: Request, operator: str, action: str, **params: Any) -> JSONResponse:
    # One fixed destination. Text, search terms and document ids never form
    # part of an engine URL. The browser cannot pick a service or an actor.
    await check_editor_assignment(request)
    status, body = await engine_request(
        "POST",
        "/api/admin/knowledge",
        tenant=get_tenant_id(request),
        json={"action": action, "params": params, "actor": operator.removeprefix("operator:")},
    )
    if status == 403:
        body = {"detail": "Access to this knowledge was denied."}
    elif status in (401, 502) or not isinstance(body, dict):
        status, body = 502, {"detail": "The knowledge service did not answer."}
    if action in {"create", "update", "remove", "restore"}:
        item = body["item"] if status in (200, 201) and isinstance(body.get("item"), dict) else {}
        await asyncio.to_thread(
            audited,
            request,
            f"helm.knowledge.{action}",
            action=action,
            status="ok" if status in (200, 201) else "denied" if status == 403 else "error",
            entry_id=item.get("id", params.get("id")),
            version=item.get("version"),
            restored_from=params.get("version"),
        )
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


@router.get("")
async def list_entries(
    request: Request,
    q: Annotated[str, Query(max_length=200)] = "",
    include_removed: bool = False,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> JSONResponse:
    operator = require_tenant_admin(request)
    return await _forward(
        request, operator, "list", q=q, include_removed=include_removed, cursor=cursor, limit=limit
    )


@router.post("/search-preview")
async def preview_search(check: SearchPreview, request: Request) -> JSONResponse:
    """Check saved shared search terms without putting them in a URL."""
    return await _forward(request, require_tenant_admin(request), "preview", query=check.query)


@router.get("/{entry_id}")
async def read_entry(entry_id: str, request: Request) -> JSONResponse:
    return await _forward(request, require_tenant_admin(request), "read", id=entry_id)


@router.get("/{entry_id}/history")
async def history(entry_id: str, request: Request) -> JSONResponse:
    return await _forward(request, require_tenant_admin(request), "history", id=entry_id)


@router.post("")
async def create_entry(change: NewEntry, request: Request) -> JSONResponse:
    return await _forward(request, require_tenant_admin(request), "create", **change.model_dump())


@router.put("/{entry_id}")
async def edit_entry(entry_id: str, change: Edit, request: Request) -> JSONResponse:
    operator = require_tenant_admin(request)
    return await _forward(request, operator, "update", id=entry_id, **change.model_dump())


@router.delete("/{entry_id}")
async def remove_entry(entry_id: str, change: Removal, request: Request) -> JSONResponse:
    operator = require_tenant_admin(request)
    return await _forward(request, operator, "remove", id=entry_id, **change.model_dump())


@router.post("/{entry_id}/restore")
async def restore_entry(entry_id: str, change: Restore, request: Request) -> JSONResponse:
    operator = require_tenant_admin(request)
    return await _forward(request, operator, "restore", id=entry_id, **change.model_dump())
