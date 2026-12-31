"""View tools (``view_*``): the main agent draws what the person is looking at.

Thin wrappers over ``robothor.views``. What this module owns:

* **Who is asking.** Always the verified human on the run, as for workspaces.
  A run with nobody behind it draws nothing.
* **What comes back.** The view's own definition, never a record or a count:
  the rows are read by the person's screen, as the person.
* **What it cannot do.** Run a record's action, or change a saved view in
  place. A change to a saved view is a new draft; keeping it is ``view_save``,
  when the person asks.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from robothor.engine.tools.handlers.rooms import _actor
from robothor.views import store
from robothor.views.errors import InvalidView, StaleRevision, ViewError, ViewNotFound
from robothor.views.spec import apply_changes
from robothor.views.wording import example, tidy, tidy_changes

if TYPE_CHECKING:
    from collections.abc import Callable

    from robothor.engine.tools.dispatch import ToolContext
    from robothor.rooms.access import Actor

HANDLERS: dict[str, Any] = {}

_NO_PERSON = {
    "error": (
        "View tools draw on a person's screen, and this run has no verified person behind "
        "it. In a workspace run, publish with room_publish_edition instead."
    )
}


def _shown(view: dict[str, Any], note: str = "", **extra: Any) -> dict[str, Any]:
    # In words: a model that reads only "state": "draft" tells the person it is saved.
    saved = view["state"] != "draft"
    if not saved:
        note += " This is a draft and is not saved. " + (
            "Only view_save keeps it, when the person asks."
            if view["canSave"]
            else "This person's role cannot save views."
        )
    return {
        "view_id": view["id"],
        "rev": view["rev"],
        "title": view["title"],
        "state": view["state"],
        "saved": saved,
        "visibility": view["visibility"],
        "blocks": view["spec"]["blocks"],
        "link": view["link"],
        **({"note": note.strip()} if note else {}),
        **extra,
    }


def _refused(exc: ViewError) -> dict[str, Any]:
    if isinstance(exc, ViewNotFound):
        return {
            "error": "No view with that id is visible to this person. Use view_list to find one.",
            "not_found": True,
        }
    if isinstance(exc, StaleRevision):
        return {
            "error": (
                "The view changed since you read it. Call view_read, then make the change "
                "again with its rev."
            ),
            "current_rev": exc.current_rev,
        }
    out: dict[str, Any] = {"error": str(exc)}
    if isinstance(exc, InvalidView) and exc.blocks:
        out["examples"] = [example(component, source) for component, source in exc.blocks[:3]]
    return out


def _tool(name: str) -> Callable[[Callable[[Actor, dict[str, Any]], dict[str, Any]]], None]:
    def register(fn: Callable[[Actor, dict[str, Any]], dict[str, Any]]) -> None:
        async def handler(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
            actor = _actor(ctx)
            if actor is None:
                return dict(_NO_PERSON)
            try:
                return await asyncio.to_thread(fn, actor, args)
            except ViewError as exc:
                return _refused(exc)

        HANDLERS[name] = handler

    return register


@_tool("view_list")
def _list(actor: Actor, _: dict[str, Any]) -> dict[str, Any]:
    return {
        "views": [
            {
                "view_id": v["id"],
                "title": v["title"],
                "visibility": v["visibility"],
                "mine": v["mine"],
                "link": v["link"],
            }
            for v in store.list_views(actor)
        ]
    }


@_tool("view_read")
def _read(actor: Actor, args: dict[str, Any]) -> dict[str, Any]:
    return _shown(store.get_view(actor, args.get("view_id")))


@_tool("view_show")
def _show(actor: Actor, args: dict[str, Any]) -> dict[str, Any]:
    # Blocks are what was asked for: a view_id beside them is blank or made up.
    if args.get("view_id") and not args.get("blocks"):
        return _shown(store.get_view(actor, args["view_id"]), shown=True)
    spec = {"version": 1, "title": args.get("title"), "blocks": tidy(args.get("blocks"))}
    return _shown(store.create_view(actor, spec), shown=True)


@_tool("view_update")
def _update(actor: Actor, args: dict[str, Any]) -> dict[str, Any]:
    view = store.get_view(actor, args.get("view_id"))
    if args.get("expected_rev") is None:
        return {
            "error": f"expected_rev is missing. The view is at rev {view['rev']}.",
            "current_rev": view["rev"],
        }
    if view["rev"] != args.get("expected_rev"):
        raise StaleRevision(view["rev"])
    blocks, kept = tidy_changes(view["spec"], args.get("blocks"))
    spec = apply_changes(
        actor,
        view["spec"],
        title=args.get("title"),
        blocks=blocks,
        remove=args.get("remove"),
    )
    notes = []
    if kept:
        notes.append(
            f"The filter on {', '.join(kept)} was kept. To take one away, give "
            "{field, remove: true} in filters."
        )
    if view["state"] == "draft":
        changed = store.update_view(actor, view["id"], view["rev"], spec=spec)
    else:
        changed = store.create_view(actor, spec)
        notes.append("The saved view is unchanged. Offer to save this one.")
    return _shown(changed, " ".join(notes), shown=True)


@_tool("view_save")
def _save(actor: Actor, args: dict[str, Any]) -> dict[str, Any]:
    view = store.get_view(actor, args.get("view_id"))
    title, visibility = args.get("title"), args.get("visibility")
    if args.get("replaces"):
        target = store.get_view(actor, args["replaces"])
        spec = view["spec"] if title is None else {**view["spec"], "title": title}
        kept = store.update_view(
            actor, target["id"], target["rev"], spec=spec, visibility=visibility
        )
        if view["state"] == "draft":
            store.delete_view(actor, view["id"], view["rev"])
        return _shown(kept, shown=True)
    kept = store.update_view(
        actor, view["id"], view["rev"], title=title, visibility=visibility, save=True
    )
    return _shown(kept, shown=True)
