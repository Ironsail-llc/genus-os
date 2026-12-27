"""Dashboard access to the tenant's installed team knowledge service."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Literal

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from robothor.engine import services
from robothor.engine.admin_remote_tools import is_bridge
from robothor.engine.auth import request_context

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)


class KnowledgeCall(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["list", "read", "history", "create", "update", "remove", "restore"]
    actor: str = Field(min_length=1)
    params: dict[str, Any]


def _invoke(tenant: str, call: KnowledgeCall) -> JSONResponse:
    provider = services.get_service("team_knowledge_v1")
    if not callable(provider):
        raise HTTPException(503, "Team knowledge is not configured for this workspace.")
    try:
        result = provider(
            tenant_id=tenant, actor=call.actor, action=call.action, params=call.params
        )
        status, body = result["status"], result["body"]
        if status == 403:
            body = {"detail": "Access to this knowledge was denied."}
        if status not in {200, 201, 400, 403, 404, 409, 422, 503} or not isinstance(body, dict):
            raise ValueError("Invalid knowledge response")
        if status in (200, 201) and call.action in {"create", "update", "remove", "restore"}:
            item = body.get("item")
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                raise ValueError("Missing knowledge receipt")
            version = item.get("version")
            if not isinstance(version, int) or isinstance(version, bool) or version < 1:
                raise ValueError("Invalid knowledge version")
            if call.action != "create" and item["id"] != call.params.get("id"):
                raise ValueError("Wrong entry in knowledge receipt")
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
