"""The tools of an app, used as one person.

Every call signs in with the person's own token, opens its own session, and
closes it: no list, session or token is kept, so nothing one person has can be
served to another. Who the person is has been settled by the caller.

A change is sent once. When its answer is lost it may or may not have been made,
and the answer here says so (``unknown``); it is never sent again to find out.
Only a 401 is tried a second time, with a renewed token: the app turned that
request away before looking at it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, TypeVar

import httpx
from mcp import ClientSession, McpError
from mcp import types as mcp
from mcp.client.streamable_http import streamable_http_client

from robothor.connections import oauth, service
from robothor.connections.errors import (
    Blocked,
    SignInRequired,
    TemporarilyUnavailable,
    UnknownTool,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Mapping

    from robothor.connections.catalog import Connector
    from robothor.connections.service import UsableToken

logger = logging.getLogger(__name__)

# The library logs what it sends and what it cannot read: the person's words.
logging.getLogger("mcp.client.streamable_http").setLevel(logging.CRITICAL)

#: One exchange with an app, from opening the session to closing it.
CALL_SECONDS = 60.0

_T = TypeVar("_T")


@dataclass(frozen=True)
class AppTool:
    name: str
    #: What the app calls it for people. May be empty.
    title: str
    description: str
    input_schema: dict[str, Any]
    #: The app, or an admin, says it only reads. Anything else is a change.
    reads: bool
    #: With these values of these arguments it only reads (``Connector.read_tools``).
    reads_when: dict[str, list[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class Answer:
    state: Literal["done", "failed", "unknown"]
    text: str = ""


@dataclass
class _Wire:
    """What the app answered to each request of one exchange, by method."""

    statuses: dict[str, int | None] = field(default_factory=dict)

    @property
    def refused_token(self) -> bool:
        return 401 in self.statuses.values()

    async def sent(self, request: httpx.Request) -> None:
        if request.method == "POST":
            self.statuses[json.loads(request.content)["method"]] = None

    async def answered(self, response: httpx.Response) -> None:
        if response.request.method == "POST":
            self.statuses[json.loads(response.request.content)["method"]] = response.status_code


class _NoAnswer(Exception):  # noqa: N818 - says what is so
    def __init__(self, wire: _Wire) -> None:
        super().__init__()
        self.wire = wire


@asynccontextmanager
async def _session(token: UsableToken, wire: _Wire) -> AsyncIterator[ClientSession]:
    async with (
        oauth._client(token.mcp_url) as http,
        _opened(http, token, wire) as session,
    ):
        yield session


@asynccontextmanager
async def _opened(
    http: httpx.AsyncClient, token: UsableToken, wire: _Wire
) -> AsyncIterator[ClientSession]:
    http.timeout = httpx.Timeout(CALL_SECONDS, connect=oauth.REQUEST_SECONDS)
    http.headers["Authorization"] = f"Bearer {token.access_token}"
    http.event_hooks = {"request": [wire.sent], "response": [wire.answered]}
    async with (
        streamable_http_client(token.mcp_url, http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        yield session


async def _with_app(
    who: tuple[str, str, str], work: Callable[[ClientSession, _Wire], Awaitable[_T]]
) -> _T:
    """``work`` in a session of this person's own. ``_NoAnswer`` when it broke."""
    token = await service.usable_token(*who)
    for renewed in (False, True):
        wire, got = _Wire(), []
        try:
            async with asyncio.timeout(CALL_SECONDS), _session(token, wire) as session:
                got.append(await work(session, wire))
        except Exception as exc:  # noqa: BLE001 - its text may quote the person or the token
            if not got:
                logger.warning("connections: %s broke off: %s", who[2], type(exc).__name__)
        if got:  # whatever happened while closing
            return got[0]
        if not wire.refused_token:
            raise _NoAnswer(wire)
        if not renewed:
            token = await service.usable_token(*who, rejected=token.access_token)
    raise SignInRequired


async def _tools(session: ClientSession, connector: Connector) -> list[AppTool]:
    found: list[AppTool] = []
    cursor: str | None = None
    while True:
        page = await session.list_tools(params=mcp.PaginatedRequestParams(cursor=cursor))
        for tool in page.tools:
            if connector.blocks(tool.name):
                continue
            notes = tool.annotations
            found.append(
                AppTool(
                    name=tool.name,
                    title=tool.title or (notes and notes.title) or "",
                    description=tool.description or "",
                    input_schema=tool.inputSchema,
                    reads=bool(notes and notes.readOnlyHint is True) or connector.reads(tool.name),
                    reads_when=connector.reads_when(tool.name),
                )
            )
        cursor = page.nextCursor
        if not cursor:
            return found


def _text(result: mcp.CallToolResult) -> str:
    parts = [
        part.text if isinstance(part, mcp.TextContent) else f"[{part.type}]"
        for part in result.content
    ]
    if not parts and result.structuredContent is not None:
        return json.dumps(result.structuredContent, ensure_ascii=False)
    return "\n".join(parts)


async def _call(
    session: ClientSession, wire: _Wire, tool: str, arguments: dict[str, Any]
) -> Answer:
    # Not session.call_tool: that may list the tools again afterwards, and raise
    # over the shape of an answer to a change that was made.
    request = mcp.CallToolRequest(params=mcp.CallToolRequestParams(name=tool, arguments=arguments))
    try:
        result = await session.send_request(mcp.ClientRequest(request), mcp.CallToolResult)
    except McpError as exc:
        if wire.statuses.get("tools/call") != 200 or exc.error.code == mcp.CONNECTION_CLOSED:
            raise
        return Answer("failed", exc.error.message)
    return Answer("failed" if result.isError else "done", _text(result))


def _allowed(connector: Connector, tool: str, arguments: Mapping[str, Any]) -> None:
    if connector.blocks(tool, arguments):
        raise Blocked


async def list_tools(tenant_id: str, user_id: str, connector_id: str) -> list[AppTool]:
    """The tools this person has in the app, without those an admin blocked."""
    connector = await service.offered_to(tenant_id, user_id, connector_id)
    try:
        return await _with_app(
            (tenant_id, user_id, connector_id), lambda session, _: _tools(session, connector)
        )
    except _NoAnswer:
        raise TemporarilyUnavailable from None


async def use(
    tenant_id: str, user_id: str, connector_id: str, tool: str, arguments: dict[str, Any]
) -> tuple[AppTool, Answer | None]:
    """Call a tool that reads. For a call nobody says only reads the answer is
    None and nothing was called: that is a :func:`change`."""
    connector = await service.offered_to(tenant_id, user_id, connector_id)
    _allowed(connector, tool, arguments)

    async def look(session: ClientSession, wire: _Wire) -> tuple[AppTool | None, Answer | None]:
        found = next((t for t in await _tools(session, connector) if t.name == tool), None)
        if found is None or not (found.reads or connector.reads(tool, arguments)):
            return found, None
        found = replace(found, reads=True)
        return found, await _call(session, wire, tool, arguments)

    try:
        found, answer = await _with_app((tenant_id, user_id, connector_id), look)
    except _NoAnswer:
        raise TemporarilyUnavailable from None
    if found is None:
        raise UnknownTool
    return found, answer


async def change(
    tenant_id: str, user_id: str, connector_id: str, tool: str, arguments: dict[str, Any]
) -> Answer:
    """Call any tool, once. An error raised here means nothing was done."""
    connector = await service.offered_to(tenant_id, user_id, connector_id)
    _allowed(connector, tool, arguments)
    try:
        return await _with_app(
            (tenant_id, user_id, connector_id),
            lambda session, wire: _call(session, wire, tool, arguments),
        )
    except _NoAnswer as none:
        if "tools/call" not in none.wire.statuses:
            raise TemporarilyUnavailable from None
        status = none.wire.statuses["tools/call"]
    if status is not None and 300 <= status < 500 and status != 408:
        return Answer("failed", f"The app refused this ({status}).")
    return Answer("unknown")
