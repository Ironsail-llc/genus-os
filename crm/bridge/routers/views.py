"""Views bridge API: read a live list, act on a record, keep a view.

Thin over ``robothor.views``, which owns every rule. What this module adds is
who is asking (a signed-in person, from the verified token: a service token is
refused on every route) and one shape for a refusal, the same as workspaces:
``{"detail": {"error", "message", "field", ...}}`` with ``currentRev`` on a 409.

``POST /query`` is a read: ``BridgeMiddleware`` lets a viewer call it. Every
other POST, PUT and DELETE needs ``bridge:write``.

An action is audited with ids and field names, never with what was typed, and
announced on the bus the way the task routes announce theirs.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException as StarletteHTTPException

from robothor.events.bus import publish
from robothor.rooms.access import Actor
from robothor.views import store
from robothor.views.actions import ACTIONS, available, run_action
from robothor.views.errors import (
    StaleRevision,
    ViewError,
    ViewForbidden,
    ViewNotFound,
)
from robothor.views.query import column_json, run_query
from robothor.views.sources import HUMAN_ROLES, SOURCES, Extra, visible_columns
from routers._audit import audited

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Mapping, Sequence

logger = logging.getLogger(__name__)


def _problem(status: int, code: str, message: str, **extra: Any) -> JSONResponse:
    detail = {"error": code, "message": message, "field": None, **extra}
    return JSONResponse({"detail": detail}, status_code=status)


def _refusal(exc: ViewError) -> JSONResponse:
    if isinstance(exc, ViewNotFound):
        return _problem(404, exc.code, "That is not here, or you don't have access to it.")
    if isinstance(exc, StaleRevision):
        return _problem(409, exc.code, exc.message, currentRev=exc.current_rev)
    if isinstance(exc, ViewForbidden):
        return _problem(403, exc.code, exc.message)
    return _problem(422, "invalid_request", exc.message)


class _ViewsRoute(APIRoute):
    """Every views route answers refusals in the one shape."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def answer(request: Request) -> Response:
            try:
                return await handler(request)
            except ViewError as exc:
                return _refusal(exc)
            except RequestValidationError:
                return _problem(422, "invalid_request", "The request is not valid.")
            except StarletteHTTPException as exc:
                if exc.status_code == 401:
                    return _problem(401, "unauthenticated", "Sign in required.")
                return _problem(exc.status_code, "invalid_request", "The request is not valid.")
            except Exception:  # answered generically, logged in full
                logger.exception("views route failed")
                return _problem(500, "internal_error", "Something went wrong. Try again.")

        return answer


router = APIRouter(prefix="/api/views", tags=["views"], route_class=_ViewsRoute)


def _human(request: Request) -> Actor:
    """The signed-in person. Never a service, an agent's token included."""
    auth = getattr(request.state, "auth", None)
    if auth is None:
        raise HTTPException(status_code=401, detail="sign in required")
    actor = Actor.from_auth(auth)
    if actor.is_service or actor.role not in HUMAN_ROLES:
        raise ViewForbidden("Views need a signed-in person.")
    return actor


def _agents(tenant_id: str) -> Sequence[Mapping[str, Any]]:
    """The tenant's agents, as the Agents screen lists them."""
    from routers.fleet import _tenant_manifests

    return [
        {
            "id": m.get("id"),
            "name": m.get("name"),
            "department": m.get("department"),
            "model": (m.get("model") or {}).get("primary"),
        }
        for m in _tenant_manifests(tenant_id)
    ]


_EXTRA = Extra(agents=_agents)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QueryBody(_Body):
    source: str
    params: dict[str, Any] | None = None


class ActionBody(_Body):
    action: str
    target: dict[str, Any]
    input: dict[str, Any] | None = None
    expectedRev: int | None = None


class CreateBody(_Body):
    spec: dict[str, Any]
    title: str | None = None
    visibility: str = "private"


class UpdateBody(_Body):
    expectedRev: int
    spec: dict[str, Any] | None = None
    title: str | None = None
    visibility: str | None = None
    #: Keep a draft the assistant showed.
    save: bool = False


# ─── reading ─────────────────────────────────────────────────────────────


@router.get("/catalog")
def get_catalog(request: Request) -> dict[str, Any]:
    """The lists this person may read and what they may do in each."""
    actor = _human(request)
    out = []
    for source in SOURCES.values():
        if actor.role not in source.roles:
            continue
        actions = available(actor, source.ref_type)
        ids = {a["id"] for a in actions}
        out.append(
            {
                "name": source.name,
                "label": source.label,
                "refType": source.ref_type,
                "columns": [column_json(f, ids) for f in visible_columns(source)],
                "defaultColumns": list(source.default_columns),
                "actions": actions,
            }
        )
    return {"sources": out}


@router.post("/query")
def query(request: Request, body: QueryBody = Body(...)) -> dict[str, Any]:
    return run_query(_human(request), body.source, body.params, _EXTRA)


# ─── acting ──────────────────────────────────────────────────────────────


@router.post("/action")
def action(request: Request, body: ActionBody = Body(...)) -> dict[str, Any]:
    actor = _human(request)
    try:
        ref, outcome = run_action(actor, body.action, body.target, body.input, body.expectedRev)
    except ViewForbidden:
        named = body.action if body.action in ACTIONS else "unknown"
        audited(request, "view.action", action=named, status="denied")
        raise
    audited(
        request,
        "view.action",
        action=body.action,
        target_type=ref.type,
        target_id=ref.id,
        fields=sorted(body.input or {}),
    )
    if outcome.event:
        publish(
            "agent",
            outcome.event,
            {"task_id": ref.id, "agent_id": actor.user_id, "tenant_id": actor.tenant_id},
            source="bridge",
            tenant_id=actor.tenant_id,
        )
    return {"ok": True, "target": ref.json(), "message": outcome.message}


# ─── saved views ─────────────────────────────────────────────────────────


@router.get("")
def list_views(request: Request) -> dict[str, Any]:
    return {"views": store.list_views(_human(request))}


@router.get("/current")
def current(request: Request) -> dict[str, Any]:
    """The draft the assistant last showed this person, for a page that missed it."""
    return {"view": store.current_draft(_human(request))}


@router.get("/{view_id}")
def get_view(request: Request, view_id: str) -> dict[str, Any]:
    return store.get_view(_human(request), view_id)


@router.post("", status_code=201)
def create(request: Request, body: CreateBody = Body(...)) -> dict[str, Any]:
    made = store.create_view(
        _human(request), body.spec, title=body.title, saved=True, visibility=body.visibility
    )
    audited(request, "view.created", action=made["id"], visibility=made["visibility"])
    return made


@router.put("/{view_id}")
def update(request: Request, view_id: str, body: UpdateBody = Body(...)) -> dict[str, Any]:
    changed = store.update_view(
        _human(request),
        view_id,
        body.expectedRev,
        spec=body.spec,
        title=body.title,
        visibility=body.visibility,
        save=body.save,
    )
    audited(request, "view.updated", action=changed["id"], visibility=changed["visibility"])
    return changed


@router.delete("/{view_id}", status_code=204)
def delete(request: Request, view_id: str, expectedRev: int = Query(...)) -> Response:
    store.delete_view(_human(request), view_id, expectedRev)
    audited(request, "view.deleted", action=view_id)
    return Response(status_code=204)
