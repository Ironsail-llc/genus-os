"""Review list workspace tools (``room_review_*``): read, upsert, and view control.

Deliberately exposes NO decision tool: fixed buttons in the workspace UI are
the only way a human records a decision. Agents may upsert items (with AI
suggestions kept separate from human-confirmed fields), read the list or open
item, and dynamically filter/sort/highlight the user's open view when asked
in chat.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from robothor.engine.tools.handlers.rooms import _actor, _bound_room_id, _unverified
from robothor.events import bus
from robothor.rooms import access, review
from robothor.rooms.errors import RoomError, RoomForbidden, RoomNotFound
from robothor.rooms.keys import canonical_uuid
from robothor.rooms.models import room_link

if TYPE_CHECKING:
    from robothor.engine.tools.dispatch import ToolContext

logger = logging.getLogger(__name__)
HANDLERS: dict[str, Any] = {}

_NOT_FOUND = {
    "error": (
        "No review workspace with that id is visible to you. Use room_list to find "
        "workspaces you can open; never guess an id or pass a title."
    ),
    "not_found": True,
}
_UNVERIFIED = {
    "error": (
        "The person on this run is not verified, so workspace tools are refused. "
        "Ask them to sign in on a verified channel."
    )
}


def _resolve_room_id(args: dict[str, Any], ctx: ToolContext) -> str | None:
    raw = args.get("room_id")
    if isinstance(raw, str) and raw.strip():
        return canonical_uuid(raw.strip())
    return _bound_room_id(ctx.tenant_id)


def _publish_view_event(
    tenant_id: str, room_id: str, user_id: str, payload: dict[str, Any]
) -> None:
    bus.publish(
        "agent",
        "room.review_view",
        {"room_id": room_id, "tenant_id": tenant_id, "user_id": user_id, **payload},
        tenant_id=tenant_id,
    )


async def _room_review_list_items(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    if _unverified(ctx):
        return _UNVERIFIED
    room_id = _resolve_room_id(args, ctx)
    if room_id is None:
        return _NOT_FOUND
    actor = _actor(ctx)
    if actor is None:
        return {
            "error": "A verified person or bound workspace run is required to list review items."
        }
    try:
        items = await asyncio.to_thread(
            review.list_items,
            actor,
            room_id,
            filters=args.get("filters"),
            sort=args.get("sort"),
            search=args.get("search"),
            limit=int(args.get("limit") or 50),
        )
    except RoomNotFound:
        return _NOT_FOUND
    except (RoomForbidden, RoomError, ValueError) as exc:
        return {"error": str(exc)}
    return {
        "room_id": room_id,
        "link": room_link(room_id),
        "count": len(items),
        "items": [review.item_json(it) for it in items],
    }


def _resolve_item_id(args: dict[str, Any], ctx: ToolContext) -> str | None:
    raw = args.get("item_id")
    if isinstance(raw, str) and raw.strip():
        return canonical_uuid(raw.strip())
    from robothor.rooms.run_context import current_room_run

    run = current_room_run()
    if run is not None and run.tenant_id == ctx.tenant_id:
        selected = run.ui_context.get("selected_item_id")
        if isinstance(selected, str) and selected.strip():
            return canonical_uuid(selected.strip())
    return None


async def _room_review_get_item(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    if _unverified(ctx):
        return _UNVERIFIED
    room_id = _resolve_room_id(args, ctx)
    item_id = _resolve_item_id(args, ctx)
    if room_id is None or item_id is None:
        return _NOT_FOUND
    actor = _actor(ctx)
    if actor is None:
        return {"error": "A verified person is required to read a review item."}
    try:
        item, decisions = await asyncio.to_thread(review.get_item, actor, room_id, item_id)
    except RoomNotFound:
        return _NOT_FOUND
    except (RoomForbidden, RoomError, ValueError) as exc:
        return {"error": str(exc)}
    return {
        "room_id": room_id,
        "link": room_link(room_id),
        "item": review.item_json(item),
        "decisions": [review.decision_json(d) for d in decisions],
    }


async def _room_review_upsert_item(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    if _unverified(ctx):
        return _UNVERIFIED
    room_id = _resolve_room_id(args, ctx)
    if room_id is None:
        return _NOT_FOUND
    actor = _actor(ctx)
    if actor is not None:
        try:
            await asyncio.to_thread(access.require, actor, room_id, "post")
        except RoomNotFound:
            return _NOT_FOUND
        except RoomForbidden as exc:
            return {"error": str(exc)}
    try:
        saved = await asyncio.to_thread(
            review.upsert_item,
            ctx.tenant_id,
            room_id,
            external_key=str(args.get("external_key") or ""),
            title=str(args.get("title") or ""),
            subtitle=str(args.get("subtitle") or ""),
            status=str(args.get("status") or "new"),
            priority_score=args.get("priority_score"),
            fields=args.get("fields"),
            suggested_fields=args.get("suggested_fields"),
            sections=args.get("sections"),
            crm_person_id=args.get("crm_person_id"),
            crm_company_id=args.get("crm_company_id"),
            operation_action_id=args.get("operation_action_id"),
        )
    except RoomNotFound:
        return _NOT_FOUND
    except (RoomError, ValueError) as exc:
        return {"error": str(exc)}
    return {
        "ok": True,
        "room_id": room_id,
        "link": room_link(room_id),
        "item": review.item_json(saved),
    }


async def _room_review_set_view(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Adjust the active filter/sort/search/selected item shown to the user in
    chat. Display-only: validates against the workspace schema and never alters
    fixed buttons or records a decision."""
    if _unverified(ctx):
        return _UNVERIFIED
    actor = _actor(ctx)
    if actor is None:
        return {
            "error": "room_review_set_view requires an interactive turn with a signed-in person."
        }
    room_id = _resolve_room_id(args, ctx)
    if room_id is None:
        return _NOT_FOUND
    try:
        room = await asyncio.to_thread(access.require, actor, room_id, "read")
    except RoomNotFound:
        return _NOT_FOUND
    except RoomForbidden as exc:
        return {"error": str(exc)}
    if room.kind != "review":
        return _NOT_FOUND
    schema = dict(room.settings.get("review_schema") or {})
    try:
        clean_filters = review.validate_filters(args.get("filters"), schema)
        clean_sort = review.validate_sort(args.get("sort"), schema)
    except ValueError as exc:
        return {"error": str(exc)}
    selected_item_id = (
        canonical_uuid(args.get("select_item_id")) if args.get("select_item_id") else None
    )
    payload: dict[str, Any] = {
        "filters": clean_filters,
        "sort": clean_sort,
        "search": str(args.get("search") or ""),
        "select_item_id": selected_item_id,
        "label": str(args.get("label") or "").strip(),
    }
    try:
        await asyncio.to_thread(_publish_view_event, ctx.tenant_id, room.id, actor.user_id, payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning("room_review_set_view event publish failed: %s", exc)
    return {"ok": True, "room_id": room.id, "link": room_link(room.id), "view": payload}


HANDLERS["room_review_list_items"] = _room_review_list_items
HANDLERS["room_review_get_item"] = _room_review_get_item
HANDLERS["room_review_upsert_item"] = _room_review_upsert_item
HANDLERS["room_review_set_view"] = _room_review_set_view
