"""A person's own sign-ins to other apps. Thin over ``robothor.connections``.

Only the signed-in person, and only in their own company: a service token and an
admin acting in another company are refused on every route, and no route takes a
user id. No answer holds a token.

``GET /callback`` changes state although it is a GET, because another app sends
the browser back with one. It does nothing without a sign-in this same person
started with ``POST /{connector}/start`` in the last minutes, and only once. It
answers JSON: the registered address is the dashboard page ``/connections/callback``,
which passes its query here with the person's session and shows the result.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute

from robothor.connections import service
from robothor.connections.errors import AccountInactive, ConnectionsError
from routers._audit import audited

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

_STATUS = {
    "account_inactive": 403,
    "not_connected": 404,
    "unknown_connector": 404,
    "sign_in_refused": 400,
    "not_set_up": 503,
    "app_setup_problem": 503,
    "temporarily_unavailable": 503,
}


class _ConnectionsRoute(APIRoute):
    """Every refusal in one shape: ``{"detail": {"error", "message"}}``."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def answer(request: Request) -> Response:
            try:
                return await handler(request)
            except ConnectionsError as exc:
                return JSONResponse(
                    {"detail": {"error": exc.code, "message": exc.message}},
                    status_code=_STATUS.get(exc.code, 400),
                )

        return answer


_PREFIX = "/api/connections"


class _QuerylessAccessLog(logging.Filter):
    """Drop the query of these requests from the server's access log: the callback's
    holds the code and state of someone's sign-in."""

    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn's: (client, method, path with query, http version, status). Its
        # formatter unpacks them, so the shape must stay.
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and str(args[2]).startswith(f"{_PREFIX}/"):
            record.args = (*args[:2], str(args[2]).partition("?")[0], *args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(_QuerylessAccessLog())

router = APIRouter(prefix=_PREFIX, tags=["connections"], route_class=_ConnectionsRoute)


def _person(request: Request) -> tuple[str, str]:
    """The signed-in person, at home: ``(tenant, account id)``."""
    auth = getattr(request.state, "auth", None)
    if auth is None or auth.is_service or auth.is_acting:
        raise AccountInactive
    return str(auth.tenant_id), str(auth.user_id)


def _json(listed: service.Listed) -> dict[str, Any]:
    return {
        "connector": listed.connector,
        "name": listed.name,
        "description": listed.description,
        "state": listed.state,
        "accountLabel": listed.label,
        "scopes": listed.scopes,
        "connectedAt": listed.connected_at.isoformat() if listed.connected_at else None,
    }


@router.get("")
def list_connections(request: Request) -> dict[str, Any]:
    return {"connections": [_json(c) for c in service.listing(*_person(request))]}


@router.post("/{connector}/start")
async def start(request: Request, connector: str) -> dict[str, Any]:
    begun = await service.start(*_person(request), connector)
    await asyncio.to_thread(audited, request, "connection.started", action=connector)
    return {
        "authorizationUrl": begun.authorization_url,
        "expiresAt": begun.expires_at.isoformat(),
    }


@router.get("/callback")
async def callback(
    request: Request,
    state: str = "",
    code: str | None = None,
    iss: str | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    done = await service.finish(*_person(request), state=state, code=code, iss=iss, error=error)
    await asyncio.to_thread(audited, request, "connection.connected", action=done.connector)
    return {"connection": _json(done)}


@router.delete("/{connector}")
async def disconnect(request: Request, connector: str) -> dict[str, Any]:
    """``revoked`` says whether the other app confirmed it ended the sign-in. The
    tokens are deleted here either way."""
    revoked = await service.disconnect(*_person(request), connector)
    await asyncio.to_thread(
        audited, request, "connection.disconnected", action=connector, revoked=revoked
    )
    return {"ok": True, "revoked": revoked}
