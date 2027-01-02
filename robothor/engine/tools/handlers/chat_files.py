"""The files of a private Assistant chat: list them, read one, make one.

Thin over ``robothor.assistant.files``. Which chat, and whose, comes from the
run's own session key, never from an argument, so these answer the Assistant in
a person's private chat and nobody else. A scanned page is read by the
instance's own vision model only (``documents.read_scanned_pages``).
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from robothor.assistant import files
from robothor.assistant.errors import AssistantInvalid, AssistantNotFound
from robothor.assistant.keys import ASSISTANT_AGENT, parse_assistant_key
from robothor.assistant.reading import PART_CHARS, read_part
from robothor.assistant.store import owner_of_session_key
from robothor.engine.documents import DocumentError, create_document, read_scanned_pages
from robothor.engine.documents.scans import MAX_PAGES_PER_CALL
from robothor.engine.session_registry import lookup
from robothor.rooms.access import Actor

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from robothor.engine.tools.dispatch import ToolContext

    Tool = Callable[[Actor, str, dict[str, Any]], Awaitable[dict[str, Any]]]

HANDLERS: dict[str, Any] = {}


async def _whose_chat(ctx: ToolContext) -> tuple[Actor, str] | None:
    """The person and the chat this run answers, when it is their private chat."""
    session = lookup(ctx.run_id)
    if session is None or ctx.agent_id != ASSISTANT_AGENT:
        return None
    key = str(session.run.trigger_detail or "").removeprefix("webchat:")
    chat_id = parse_assistant_key(key)
    owner = await asyncio.to_thread(owner_of_session_key, key, ctx.tenant_id)
    if chat_id is None or owner is None or owner != ctx.user_id:
        return None
    return Actor(owner, ctx.user_role, ctx.tenant_id), chat_id


def _tool(name: str) -> Callable[[Tool], None]:
    def register(tool: Tool) -> None:
        async def handler(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
            found = await _whose_chat(ctx)
            if found is None:
                return {"error": "This works only in a person's own private Assistant chat."}
            try:
                return await tool(*found, args)
            except AssistantNotFound:
                return {"error": "No such file here. Use list_chat_files to see which there are."}
            except (AssistantInvalid, DocumentError) as exc:
                return {"error": str(exc)}

        HANDLERS[name] = handler

    return register


@_tool("list_chat_files")
async def _list(actor: Actor, chat_id: str, _: dict[str, Any]) -> dict[str, Any]:
    found = await asyncio.to_thread(files.files_in_reach, actor, chat_id)
    return {
        "files": [
            {
                "file_id": f["id"],
                "name": f["name"],
                "about": f["detail"],
                "from": "the project" if f["projectId"] else "this chat",
                **({"cannot_be_read": True} if f["state"] == "failed" else {}),
            }
            for f in found
        ]
    }


@_tool("get_chat_file")
async def _read(actor: Actor, chat_id: str, args: dict[str, Any]) -> dict[str, Any]:
    file = await asyncio.to_thread(files.open_file, actor, chat_id, args.get("file_id"))
    about = {"file_id": file.id, "name": file.name}
    if args.get("pages"):
        return about | await _read_scans(actor, file, args["pages"])
    cursor = args.get("cursor") or None
    part = await asyncio.to_thread(
        read_part, file.data, file.name, cursor=None if cursor is None else str(cursor)
    )
    out: dict[str, Any] = {**about, "about": part.total, "text": part.text, "notes": part.notes}
    if part.scanned_pages:
        out["scanned_pages"] = part.scanned_pages
        out["next_step"] = (
            "The scanned pages are pictures and their words are not in this text. To read "
            "them, call get_chat_file again with pages, three at a time."
        )
    if part.next_cursor:
        out |= {"next_cursor": part.next_cursor, "not_shown": part.omitted}
    return {key: value for key, value in out.items() if value not in ("", [])}


async def _read_scans(actor: Actor, file: files.OpenFile, pages: Any) -> dict[str, Any]:
    if not isinstance(pages, list) or not all(type(p) is int for p in pages):
        raise AssistantInvalid("pages is a list of page numbers, such as [1, 2, 3].")
    asked = sorted(set(pages))
    wanted, left = asked[:MAX_PAGES_PER_CALL], asked[MAX_PAGES_PER_CALL:]
    told = {page: f"[Page {page}]\n{file.scans[page]}" for page in wanted if page in file.scans}
    if new := [page for page in wanted if page not in told]:
        reading = await read_scanned_pages(file.data, file.name, pages=new)
        told |= {page.page: type(reading)([page], "").text for page in reading.pages}
        if whole := {p.page: p.text for p in reading.pages if p.text and p.complete}:
            await asyncio.to_thread(files.keep_scans, actor, file.id, whole)
    text = told[wanted[0]]
    if len(text) > PART_CHARS:
        cut = "\n(the rest of this page is not shown)"
        text = text[: PART_CHARS - len(cut)] + cut
    for n, page in enumerate(wanted[1:], 1):
        if len(text) + len(told[page]) + 2 > PART_CHARS:  # like any other part
            left = wanted[n:] + left
            break
        text += f"\n\n{told[page]}"
    return {"text": text, **({"pages_left": left} if left else {})}


@_tool("create_chat_document")
async def _create(actor: Actor, chat_id: str, args: dict[str, Any]) -> dict[str, Any]:
    kind = str(args.get("kind") or "")
    request = {k: args[k] for k in ("file_name", "title", "blocks", "sheets") if args.get(k)}
    made = await asyncio.to_thread(create_document, request, kind)
    # The person's own spelling: the writer's name for the file is plain ASCII.
    name = files.clean_name(str(request["file_name"]))
    if name.lower().endswith(f".{kind}"):
        name = name[: -len(kind) - 1]
    kept = await asyncio.to_thread(
        files.add_made_file,
        actor,
        chat_id,
        name=f"{name}.{kind}",
        mime=made.mime_type,
        data=made.data,
    )
    return {
        "file_id": kept["id"],
        "name": kept["name"],
        "about": kept["detail"],
        "notes": made.notes,
        "shown": "The person sees this file under your answer and can open and save it. Say "
        "in a sentence what is in it; do not repeat it or write a link.",
    }
