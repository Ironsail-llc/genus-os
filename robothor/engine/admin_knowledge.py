"""Dashboard access to the tenant's installed team knowledge service."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Literal

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from robothor.engine import operator_access, services
from robothor.engine.admin_remote_tools import is_bridge
from robothor.engine.auth import request_context

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)


class KnowledgeCall(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["list", "read", "history", "preview", "create", "update", "remove", "restore"]
    actor: str = Field(min_length=1)
    params: dict[str, Any]


def _show_authors(body: dict[str, Any]) -> dict[str, Any]:
    """Resolve only staff records in the same way as standing instructions.

    Enrich copies of the service response. Its history and the audit trail
    keep the original stable identifiers.
    """
    field = next((key for key in ("item", "items", "versions") if key in body), None)
    if field is None:
        return body
    entries = [body[field]] if field == "item" else body[field]
    actors = list(
        dict.fromkeys(
            entry["updated_by"]
            for entry in entries
            if entry.get("kind") != "external"
            and isinstance(entry.get("updated_by"), str)
            and entry["updated_by"]
        )
    )
    if not actors:
        return body
    named = operator_access.named([{"actor": actor} for actor in actors])
    names = {actor: resolved["actor"] for actor, resolved in zip(actors, named, strict=True)}
    rows = [
        {**entry, "updated_by_name": names[entry["updated_by"]]}
        if entry.get("kind") != "external" and entry.get("updated_by") in names
        else entry
        for entry in entries
    ]
    return {**body, field: rows[0] if field == "item" else rows}


def _invoke(tenant: str, call: KnowledgeCall) -> JSONResponse:
    provider = services.get_service("team_knowledge_v1")
    if not callable(provider):
        raise HTTPException(503, "Team knowledge is not configured for this workspace.")
    from robothor.knowledge.team import team_knowledge

    if call.action == "preview" and provider is not team_knowledge:
        raise HTTPException(
            503, "This knowledge service does not support the built-in search check."
        )
    try:
        result = provider(
            tenant_id=tenant, actor=call.actor, action=call.action, params=call.params
        )
        status, body = result["status"], result["body"]
        if status == 403:
            body = {"detail": "Access to this knowledge was denied."}
        if status not in {200, 201, 400, 403, 404, 409, 422, 503} or not isinstance(body, dict):
            raise ValueError("Invalid knowledge response")
        if status in (200, 201) and call.action in {
            "read",
            "create",
            "update",
            "remove",
            "restore",
        }:
            item = body.get("item")
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                raise ValueError("Missing knowledge receipt")
            version = item.get("version")
            if (
                not isinstance(version, int)
                or isinstance(version, bool)
                or not 1 <= version < 2**53
            ):
                raise ValueError("Invalid knowledge version")
            if (
                item.get("kind") != "taught"
                or not isinstance(item.get("title"), str)
                or not isinstance(item.get("body"), str)
                or not isinstance(item.get("removed"), bool)
                or not isinstance(item.get("staff_only"), bool)
            ):
                raise ValueError("Incomplete knowledge document")
            if call.action != "create" and item["id"] != call.params.get("id"):
                raise ValueError("Wrong entry in knowledge receipt")
        if status in (200, 201):
            body = _show_authors(body)
        if status == 200 and call.action == "list":
            body = {key: value for key, value in body.items() if key != "built_in_recall"}
            if provider is team_knowledge:
                body["built_in_recall"] = True
        return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})
    except Exception as exc:
        # A provider exception can carry the document text.
        logger.warning("Team knowledge %s failed (%s)", call.action, type(exc).__name__)
        raise HTTPException(503, "Team knowledge is temporarily unavailable.") from None


def register(app: FastAPI) -> None:
    """Engine middleware verifies the token scope and binds it to this tenant."""

    @app.post("/api/admin/knowledge")
    async def knowledge(request: Request, call: KnowledgeCall) -> JSONResponse:
        auth = request_context(request)
        if not is_bridge(auth):
            raise HTTPException(403, "The dashboard bridge is required.")
        return await asyncio.to_thread(_invoke, auth.tenant_id, call)
