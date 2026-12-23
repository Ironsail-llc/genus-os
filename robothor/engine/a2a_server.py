"""Engine A2A v1.0 HTTP+SSE server routes.

Mounted inside ``create_health_app`` under ``/a2a/v1``. Every route requires
``engine:control`` via ``robothor.engine.auth._CONTROL_PATHS`` and verifies
``request_context(request)`` so it fails closed even if mounted standalone.

Wire format strictly conforms to A2A v1.0 ProtoJSON:
- ``POST /a2a/v1/agents/{agent_id}/message:send`` (and ``POST /a2a/v1/message:send``)
  return ``SendMessageResponse`` (``{"task": <Task>}``).
- ``POST /a2a/v1/agents/{agent_id}/message:stream`` (and ``POST /a2a/v1/message:stream``)
  stream ``StreamResponse`` frames (``{"statusUpdate": ...}`` / ``{"artifactUpdate": ...}``).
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
    MAX_WAIT_SECONDS,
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
    SendMessageResponse,
    StreamResponse,
    TaskArtifactUpdateEvent,
    TaskStatusUpdateEvent,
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

_DEFAULT_BLOCKING_WAIT_SECONDS = 60


def _resolve_dispatcher(fallback: A2ADispatcher) -> A2ADispatcher:
    """Use the process-wide dispatcher if registered (allows test injection), else fallback."""
    current = get_dispatcher()
    return current if current is not None else fallback


def _caller_id(request: Request) -> str:
    ctx = request_context(request)
    return str(getattr(ctx, "actor_id", None) or getattr(ctx, "user_id", None) or "unknown")


def _is_privileged(request: Request) -> bool:
    ctx = request_context(request)
    return bool(
        getattr(ctx, "is_service", False)
        or getattr(ctx, "role", "") in {"owner", "admin"}
        or ctx.has_scope("engine:control")
    )


def _base_url(request: Request, config: EngineConfig) -> str:
    base = str(request.base_url).rstrip("/")
    return base or f"http://127.0.0.1:{config.port}"


def _format_sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"


def _resolve_target_agent(
    path_agent_id: str | None,
    query_agent_id: str | None,
    metadata: dict[str, Any] | None,
) -> str:
    meta = metadata or {}
    candidate = (
        path_agent_id or query_agent_id or meta.get("targetAgent") or meta.get("target_agent") or ""
    )
    return str(candidate).strip()


def _resolve_wait_seconds(
    return_immediately: bool,
    query_wait: int | None,
    metadata: dict[str, Any] | None,
) -> int:
    if return_immediately:
        return 0
    raw = query_wait
    if raw is None and isinstance(metadata, dict):
        raw = metadata.get("waitSeconds")
    if raw is None:
        return _DEFAULT_BLOCKING_WAIT_SECONDS
    try:
        return max(0, min(int(raw), MAX_WAIT_SECONDS))
    except (TypeError, ValueError):
        return _DEFAULT_BLOCKING_WAIT_SECONDS


def _wrap_stream_event(event: TaskStatusUpdateEvent | TaskArtifactUpdateEvent) -> dict[str, Any]:
    if isinstance(event, TaskStatusUpdateEvent):
        return StreamResponse(status_update=event).to_wire_dict()
    return StreamResponse(artifact_update=event).to_wire_dict()


def create_a2a_router(config: EngineConfig, fallback_dispatcher: A2ADispatcher) -> APIRouter:
    """Build the FastAPI APIRouter for ``/a2a/v1``."""
    router = APIRouter(prefix="/a2a/v1", tags=["a2a"])

    async def _do_send(
        body: SendMessageRequest,
        request: Request,
        *,
        path_agent_id: str | None = None,
        query_agent_id: str | None = None,
        wait_seconds_query: int | None = None,
    ) -> JSONResponse:
        auth = request_context(request)
        if body.tenant and body.tenant != auth.tenant_id:
            raise HTTPException(status_code=403, detail="tenant mismatch")

        meta = body.metadata or {}
        target = _resolve_target_agent(path_agent_id, query_agent_id, meta)
        if not target:
            raise HTTPException(
                status_code=400,
                detail="target agent is required (use /a2a/v1/agents/{agent_id}/message:send or metadata.targetAgent)",
            )

        dispatcher = _resolve_dispatcher(fallback_dispatcher)
        wait_s = _resolve_wait_seconds(
            body.configuration.return_immediately, wait_seconds_query, meta
        )
        try:
            task = await dispatcher.send_message(
                target_agent_id=target,
                message=body.message,
                caller_agent_id=_caller_id(request),
                tenant_id=auth.tenant_id,
                context_id=body.message.context_id,
                correlation_id=str(meta.get("correlationId") or "") or None,
                idempotency_key=str(meta.get("idempotencyKey") or "") or None,
                skill_id=str(meta.get("skillId") or "") or None,
                crm_task_id=str(meta.get("crmTaskId") or "") or None,
                wait_seconds=wait_s,
                metadata=body.metadata,
            )
        except A2AAgentNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except A2AAccessDeniedError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(SendMessageResponse(task=task).to_wire_dict())

    async def _do_stream(
        body: SendMessageRequest,
        request: Request,
        *,
        path_agent_id: str | None = None,
        query_agent_id: str | None = None,
    ) -> StreamingResponse:
        auth = request_context(request)
        if body.tenant and body.tenant != auth.tenant_id:
            raise HTTPException(status_code=403, detail="tenant mismatch")

        meta = body.metadata or {}
        target = _resolve_target_agent(path_agent_id, query_agent_id, meta)
        if not target:
            raise HTTPException(
                status_code=400,
                detail="target agent is required (use /a2a/v1/agents/{agent_id}/message:stream or metadata.targetAgent)",
            )

        dispatcher = _resolve_dispatcher(fallback_dispatcher)
        try:
            task = await dispatcher.send_message(
                target_agent_id=target,
                message=body.message,
                caller_agent_id=_caller_id(request),
                tenant_id=auth.tenant_id,
                context_id=body.message.context_id,
                correlation_id=str(meta.get("correlationId") or "") or None,
                idempotency_key=str(meta.get("idempotencyKey") or "") or None,
                skill_id=str(meta.get("skillId") or "") or None,
                crm_task_id=str(meta.get("crmTaskId") or "") or None,
                wait_seconds=0,
                metadata=body.metadata,
            )
        except A2AAgentNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except A2AAccessDeniedError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        async def _event_stream() -> AsyncIterator[str]:
            async for event in dispatcher.subscribe_task(task.id, tenant_id=auth.tenant_id):
                yield _format_sse(_wrap_stream_event(event))

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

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

    @router.post("/agents/{agent_id}/message:send")
    async def send_agent_message(
        agent_id: str,
        body: SendMessageRequest,
        request: Request,
        wait_seconds: int | None = None,
    ) -> JSONResponse:
        return await _do_send(
            body, request, path_agent_id=agent_id, wait_seconds_query=wait_seconds
        )

    @router.post("/agents/{agent_id}/message:stream")
    async def stream_agent_message(
        agent_id: str,
        body: SendMessageRequest,
        request: Request,
    ) -> StreamingResponse:
        return await _do_stream(body, request, path_agent_id=agent_id)

    @router.post("/message:send")
    async def send_message(
        body: SendMessageRequest,
        request: Request,
        agent_id: str | None = None,
        wait_seconds: int | None = None,
    ) -> JSONResponse:
        return await _do_send(
            body, request, query_agent_id=agent_id, wait_seconds_query=wait_seconds
        )

    @router.post("/message:stream")
    async def stream_message(
        body: SendMessageRequest,
        request: Request,
        agent_id: str | None = None,
    ) -> StreamingResponse:
        return await _do_stream(body, request, query_agent_id=agent_id)

    @router.get("/tasks/{task_id}")
    async def get_task(task_id: str, request: Request) -> JSONResponse:
        auth = request_context(request)
        dispatcher = _resolve_dispatcher(fallback_dispatcher)
        try:
            task = await dispatcher.get_task(
                task_id,
                tenant_id=auth.tenant_id,
                caller_agent_id=_caller_id(request),
                allow_privileged=_is_privileged(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        return JSONResponse(task.to_wire_dict(), headers={"Cache-Control": "no-store"})

    @router.post("/tasks/{task_id}:reply")
    async def reply_task(
        task_id: str,
        body: ReplyTaskRequest,
        request: Request,
        wait_seconds: int | None = None,
    ) -> JSONResponse:
        auth = request_context(request)
        dispatcher = _resolve_dispatcher(fallback_dispatcher)
        wait_s = _resolve_wait_seconds(
            body.configuration.return_immediately, wait_seconds, body.metadata
        )
        try:
            task = await dispatcher.reply_task(
                task_id,
                body.message,
                caller_agent_id=_caller_id(request),
                tenant_id=auth.tenant_id,
                requested_state=body.state,
                wait_seconds=wait_s,
                allow_privileged=_is_privileged(request),
            )
        except A2ATaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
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
        if body is not None and body.tenant and body.tenant != auth.tenant_id:
            raise HTTPException(status_code=403, detail="tenant mismatch")
        dispatcher = _resolve_dispatcher(fallback_dispatcher)
        reason = None
        if body is not None and isinstance(body.metadata, dict):
            raw_reason = body.metadata.get("reason")
            reason = str(raw_reason) if raw_reason else None
        try:
            task = await dispatcher.cancel_task(
                task_id,
                caller_agent_id=_caller_id(request),
                tenant_id=auth.tenant_id,
                reason=reason,
                allow_privileged=_is_privileged(request),
            )
        except A2ATaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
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
