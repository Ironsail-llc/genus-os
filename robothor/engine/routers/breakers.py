"""Operator inspection and manual kill-switch HTTP routes for fleet circuit-breakers.

Mounted via :func:`robothor.engine.health._mount_subsystem_routers`:

* ``GET /api/breakers`` — live snapshot of agent error breakers, spend velocity
  windows and caps, model breakers, and active manual trips (requires
  ``engine:read``).
* ``POST /api/breakers/{scope}/trip`` — trips the manual operator kill-switch
  for ``scope`` (requires ``engine:control``).
* ``POST /api/breakers/{scope}/reset`` — resets the breaker state for ``scope``
  and clears any persisted schedule error counter (requires ``engine:control``).
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request
from pydantic import BaseModel

from robothor.engine.auth import request_context
from robothor.engine.fleet_breakers import get_fleet_breakers

logger = logging.getLogger(__name__)

_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_MAX_LOG_VALUE_LEN = 200


def _sanitize_log_value(value: Any, max_len: int = _MAX_LOG_VALUE_LEN) -> str:
    """Strip CR/LF and control characters and cap length for safe logging."""
    cleaned = str(value).replace("\r", " ").replace("\n", " ")
    cleaned = _CTRL_CHARS_RE.sub(" ", cleaned).strip()
    return cleaned[:max_len]


class TripRequest(BaseModel):
    """Optional payload for manually tripping a circuit-breaker scope."""

    reason: str = "manual operator kill-switch"


def _require_control(request: Request) -> Any:
    """Defence-in-depth check ensuring operator/admin control scope on mutations."""
    ctx = request_context(request)
    if not ctx.has_scope("engine:control"):
        raise HTTPException(status_code=403, detail="insufficient scope")
    return ctx


def get_breakers_router() -> APIRouter:
    """Build the ``/api/breakers`` APIRouter."""
    router = APIRouter(prefix="/api/breakers", tags=["breakers"])

    @router.get("")
    async def list_breakers() -> dict[str, Any]:
        """Return the live fleet circuit-breaker snapshot."""
        return get_fleet_breakers().snapshot()

    @router.post("/{scope:path}/trip")
    async def trip_breaker(
        scope: str,
        request: Request,
        body: TripRequest | None = None,
    ) -> dict[str, Any]:
        """Manually trip the operator kill-switch for ``scope``."""
        _require_control(request)
        safe_scope = _sanitize_log_value(scope)
        if not safe_scope:
            raise HTTPException(status_code=400, detail="invalid scope")
        raw_reason = body.reason if body and body.reason.strip() else "manual operator kill-switch"
        safe_reason = _sanitize_log_value(raw_reason) or "manual operator kill-switch"
        return get_fleet_breakers().agent_breaker.manual_trip(safe_scope, reason=safe_reason)

    @router.post("/{scope:path}/reset")
    async def reset_breaker(scope: str, request: Request) -> dict[str, Any]:
        """Reset breaker state for ``scope`` (manual or automatic)."""
        ctx = _require_control(request)
        safe_scope = _sanitize_log_value(scope)
        if not safe_scope:
            raise HTTPException(status_code=400, detail="invalid scope")
        fleet = get_fleet_breakers()
        result = fleet.agent_breaker.reset(safe_scope)

        if safe_scope in ("spend", "fleet:spend"):
            fleet.spend_breaker.reset()

        # Also clear any open ModelBreaker state if scope names a model
        try:
            from robothor.engine.model_breaker import get_model_breaker

            get_model_breaker().reset(safe_scope)
        except Exception:  # noqa: BLE001 - best-effort model breaker reset
            logger.debug("Model breaker reset skipped for %s", safe_scope, exc_info=True)

        # Best-effort reset of persisted schedule consecutive_errors counter
        try:
            from robothor.engine.tracking import update_schedule_state

            await asyncio.to_thread(
                update_schedule_state,
                agent_id=safe_scope,
                tenant_id=ctx.tenant_id,
                consecutive_errors=0,
            )
        except Exception:  # noqa: BLE001 - DB may be absent in unit tests
            logger.debug("Schedule state reset skipped for %s", safe_scope, exc_info=True)

        return result

    return router


def register(app: FastAPI) -> None:
    """Mount the fleet circuit-breaker operator API onto ``app``."""
    app.include_router(get_breakers_router())
