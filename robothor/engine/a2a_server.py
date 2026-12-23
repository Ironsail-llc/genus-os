"""Engine A2A v1.0 HTTP+SSE server routes.

Mounted inside ``create_health_app`` under ``/a2a/v1``. Every route is protected
by the engine's authentication middleware (``engine:read`` for GET,
``engine:write`` for POST) and verifies ``request_context(request)`` so it fails
closed even if mounted standalone.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from robothor.a2a.card import compile_agent_card, list_exposed_agent_cards
from robothor.a2a.dispatcher import (
    A2AAccessDeniedError,
    A2AAgentNotFoundError,
    A2ADispatcher,
    A2ATaskNotFoundError,
    get_dispatcher,
    set_dispatcher,
)
from robothor.a2a.models import (  # noqa: TC001 — resolved at runtime by FastAPI
    CancelTaskRequest,
    ReplyTaskRequest,
    SendMessageRequest,
)
from robothor.a2a.store import InvalidStateTransitionError
from robothor.engine.auth import request_context
from robothor.engine.config import load_agent_config

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI

    from robothor.engine.config import EngineConfig
    from robothor.engine.runner import AgentRunner

logger = logging.getLogger(__name__)


def _resolve_dispatcher(config: EngineConfig, fallback: A2ADispatcher) -> A2ADispatcher:
    """Use the process-wide dispatcher if registered (allows test injection), else fallback."""
    current = get_dispatcher()
    return current if current is not None else fallback


def _caller_id(request: Request) -> str:
    ctx = request_context(request)
    return str(getattr(ctx, "actor_id", None) or getattr(ctx, "user_id", None) or "unknown")


def _base_url(request: Request, config: EngineConfig) -> str:
    base = str(request.base_url).rstrip("/")
    return base or f"http://127.0.0.1:{config.port}"


def _format_sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"


def create_a2a_router(config: EngineConfig, fallback_dispatcher: A2ADispatcher) -> APIRouter:
    """Build the FastAPI APIRouter for ``/a2a/v1``."""
    router = APIRouter(prefix="/a2a/v1", tags=["a2a"])

    @router.get("/agents")
    async def list_agents(request: Request, visibility: str | None = None) -> JSONResponse:
        auth = request_context(request)
        cards = await asyncio.to_thread(
            list_exposed_agent_cards,
            config.manifest_dir,
            _base_url(request, config),
            auth.tenant_id,
            visibility,
        )
        return JSONResponse({"agents": [c.to_wire_dict() for c in cards]})

    @router.get("/agents/{agent_id}/agent-card")
    async def get_agent_card(agent_id: str, request: Request) -> JSONResponse:
        auth = request_context(request)
        agent_cfg = await asyncio.to_thread(load_agent_config, agent_id, config.manifest_dir)
        if agent_cfg is None or not agent_cfg.a2a.exposed:
            raise HTTPException(status_code=404, detail="agent card not found")
        card = compile_agent_card(
            agent_cfg,
            base_url=_base_url(request, config),
            tenant_id=auth.tenant_id,
        )
        return JSONResponse(card.to_wire_dict())

    @router.post("/message:send")
    async def send_message(body: SendMessageRequest, request: Request) -> JSONResponse:
        auth = request_context(request)
        target = body.target_agent_id
        if not target:
            raise HTTPException(status_code=400, detail="target agent is required")
        dispatcher = _resolve_dispatcher(config, fallback_dispatcher)
        wait_s = body.configuration.wait_seconds
        if body.configuration.blocking and wait_s == 0:
            wait_s = 60
        try:
            task = await dispatcher.send_message(
                target_agent_id=target,
                message=body.message,
                caller_agent_id=_caller_id(request),
                tenant_id=auth.tenant_id,
                context_id=body.message.context_id,
                correlation_id=body.correlation_id,
                idempotency_key=body.idempotency_key,
                skill_id=body.skill_id,
                wait_seconds=wait_s,
                metadata=body.metadata,
            )
        except A2AAgentNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except A2AAccessDeniedError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return JSONResponse(task.to_wire_dict())

    @router.post("/message:stream")
    async def stream_message(body: SendMessageRequest, request: Request) -> StreamingResponse:
        auth = request_context(request)
        target = body.target_agent_id
        if not target:
            raise HTTPException(status_code=400, detail="target agent is required")
        dispatcher = _resolve_dispatcher(config, fallback_dispatcher)
        try:
            task = await dispatcher.send_message(
                target_agent_id=target,
                message=body.message,
                caller_agent_id=_caller_id(request),
                tenant_id=auth.tenant_id,
                context_id=body.message.context_id,
                correlation_id=body.correlation_id,
                idempotency_key=body.idempotency_key,
                skill_id=body.skill_id,
                wait_seconds=0,
                metadata=body.metadata,
            )
        except A2AAgentNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except A2AAccessDeniedError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

        async def _event_stream() -> AsyncIterator[str]:
            async for event in dispatcher.subscribe_task(task.id, tenant_id=auth.tenant_id):
                yield _format_sse(event.to_wire_dict())

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/tasks/{task_id}")
    async def get_task(task_id: str, request: Request) -> JSONResponse:
        auth = request_context(request)
        dispatcher = _resolve_dispatcher(config, fallback_dispatcher)
        task = await dispatcher.get_task(task_id, tenant_id=auth.tenant_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        return JSONResponse(task.to_wire_dict(), headers={"Cache-Control": "no-store"})

    @router.post("/tasks/{task_id}:reply")
    async def reply_task(task_id: str, body: ReplyTaskRequest, request: Request) -> JSONResponse:
        auth = request_context(request)
        dispatcher = _resolve_dispatcher(config, fallback_dispatcher)
        try:
            task = await dispatcher.reply_task(
                task_id,
                body.message,
                caller_agent_id=_caller_id(request),
                tenant_id=auth.tenant_id,
                requested_state=body.state,
                wait_seconds=body.wait_seconds,
            )
        except A2ATaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except InvalidStateTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(task.to_wire_dict())

    @router.post("/tasks/{task_id}:cancel")
    async def cancel_task(
        task_id: str,
        request: Request,
        body: CancelTaskRequest | None = None,
    ) -> JSONResponse:
        auth = request_context(request)
        dispatcher = _resolve_dispatcher(config, fallback_dispatcher)
        try:
            task = await dispatcher.cancel_task(
                task_id,
                tenant_id=auth.tenant_id,
                reason=body.reason if body is not None else None,
            )
        except A2ATaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except InvalidStateTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(task.to_wire_dict())

    return router


def register(app: FastAPI, config: EngineConfig, runner: AgentRunner | None) -> A2ADispatcher:
    """Create the A2A dispatcher, register it process-wide, and mount ``/a2a/v1`` routes."""
    dispatcher = A2ADispatcher(config, runner)
    set_dispatcher(dispatcher)
    app.include_router(create_a2a_router(config, dispatcher))
    return dispatcher
