"""The tools of an app, used as one person.

Every call signs in with the person's own token, opens its own session, and
ends it: no list, session or token is kept, so nothing one person has can be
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
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, TypeVar

import httpx
from mcp import ClientSession, McpError
from mcp import types as mcp
from mcp.client.streamable_http import streamable_http_client

from robothor.connections import oauth, service
from robothor.connections.errors import (
    AnswerTooLong,
    Blocked,
    DidNotAnswer,
    OtherAccount,
    SignInRequired,
    TemporarilyUnavailable,
    UnknownTool,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Mapping

    from robothor.connections.catalog import Connector
    from robothor.connections.service import Account, UsableToken

logger = logging.getLogger(__name__)

# The library logs what it sends and what it cannot read: the person's words.
logging.getLogger("mcp.client.streamable_http").setLevel(logging.CRITICAL)

#: All of one use of an app: a token, a session, the call, and a second try after
#: a 401. Shorter than the engine allows a tool, so that it ends here, where it is
#: known whether a change was sent.
CALL_SECONDS = 60.0
#: How long the app may take to hear that a session has ended. Nobody waits for it.
GOODBYE_SECONDS = 5.0
#: The most an app may send in one session.
MOST_BYTES = 4 * 1024 * 1024
#: The most of an answer that is passed on. Everything done with it, such as masking
#: secrets, holds up the whole engine for as long as the text is long.
MOST_TEXT = 100_000

#: Goodbyes under way, held so that none is garbage collected.
_goodbyes: set[asyncio.Task[None]] = set()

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

    limit: asyncio.Timeout
    statuses: dict[str, int | None] = field(default_factory=dict)
    received: int = 0

    @property
    def refused_token(self) -> bool:
        return 401 in self.statuses.values()

    @property
    def too_long(self) -> bool:
        return self.received > MOST_BYTES

    def _note(self, request: httpx.Request, status: int | None) -> None:
        # A reply to something the app asked has no method. It is not noted: a 401 to
        # one comes after the call was taken, and must not send it again.
        if request.method == "POST" and (method := json.loads(request.content).get("method")):
            self.statuses[method] = status

    async def sent(self, request: httpx.Request) -> None:
        self._note(request, None)

    async def answered(self, response: httpx.Response) -> None:
        self._note(response.request, response.status_code)
        response.stream = _Counted(response.stream, self)

    def count(self, chunk: bytes) -> None:
        self.received += len(chunk)
        if self.too_long:  # the library would go on waiting for the rest
            with suppress(RuntimeError):  # it has just run out by itself
                self.limit.reschedule(asyncio.get_running_loop().time())
            raise httpx.ReadError("too long")


class _Counted(httpx.AsyncByteStream):
    def __init__(self, stream: Any, wire: _Wire) -> None:
        self._stream, self._wire = stream, wire

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._stream:
            self._wire.count(chunk)
            yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()


class _NoAnswer(Exception):  # noqa: N818 - says what is so
    def __init__(self, wire: _Wire) -> None:
        super().__init__()
        self.wire = wire

    @property
    def problem(self) -> TemporarilyUnavailable:
        return AnswerTooLong() if self.wire.too_long else DidNotAnswer()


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
    http.headers["Accept-Encoding"] = "identity"  # what is counted is what is read
    http.event_hooks = {"request": [wire.sent], "response": [wire.answered]}
    async with (
        streamable_http_client(token.mcp_url, http_client=http, terminate_on_close=False) as (
            read,
            write,
            session_id,
        ),
        ClientSession(read, write) as session,
    ):
        began = None
        try:
            began = await session.initialize()
            yield session
        finally:
            if opened := session_id():
                version = str(began.protocolVersion) if began else ""
                _say_goodbye(token, opened, version)


def _say_goodbye(token: UsableToken, session_id: str, version: str) -> None:
    """End the session at the app, without keeping the person waiting for it."""
    task = asyncio.create_task(_goodbye(token, session_id, version))
    _goodbyes.add(task)
    task.add_done_callback(_goodbyes.discard)


async def _goodbye(token: UsableToken, session_id: str, version: str) -> None:
    headers = {"Authorization": f"Bearer {token.access_token}", "Mcp-Session-Id": session_id}
    if version:
        headers["Mcp-Protocol-Version"] = version
    with suppress(httpx.HTTPError, TimeoutError):
        async with asyncio.timeout(GOODBYE_SECONDS), oauth._client(token.mcp_url) as http:
            async with http.stream("DELETE", token.mcp_url, headers=headers):
                pass


async def _token(
    who: tuple[str, str, str], account: Account | None, until: float, rejected: str | None
) -> UsableToken:
    try:
        async with asyncio.timeout_at(until):
            token = await service.usable_token(*who, rejected=rejected)
    except TimeoutError:
        raise TemporarilyUnavailable from None
    if account is not None and not account.same_as(token.account):
        raise OtherAccount
    return token


async def _with_app(
    who: tuple[str, str, str],
    work: Callable[[ClientSession, _Wire], Awaitable[_T]],
    account: Account | None = None,
) -> _T:
    """``work`` in a session of this person's own. ``_NoAnswer`` when it broke."""
    until = asyncio.get_running_loop().time() + CALL_SECONDS
    token = await _token(who, account, until, None)
    for renewed in (False, True):
        limit, got = asyncio.timeout_at(until), []
        wire = _Wire(limit)
        try:
            async with limit, _session(token, wire) as session:
                got.append(await work(session, wire))
        except Exception as exc:  # noqa: BLE001 - its text may quote the person or the token
            if not got:
                logger.warning("connections: %s broke off: %s", who[2], type(exc).__name__)
        if got:  # whatever happened while closing
            return got[0]
        if not wire.refused_token:
            raise _NoAnswer(wire)
        if not renewed:
            token = await _token(who, account, until, token.access_token)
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


def _cut(text: str) -> str:
    if len(text) <= MOST_TEXT:
        return text
    return f"{text[:MOST_TEXT]}\n[Cut here: the app's answer was longer than this.]"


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
        return Answer("failed", _cut(exc.error.message))
    return Answer("failed" if result.isError else "done", _cut(_text(result)))


def _allowed(connector: Connector, tool: str, arguments: Mapping[str, Any]) -> None:
    if connector.blocks(tool, arguments):
        raise Blocked


async def check_sign_in(tenant_id: str, user_id: str, connector_id: str) -> None:
    """Raise when the person has to sign in again, which at times only the app
    knows. Any other trouble is no answer to that, and passes."""

    async def nothing(_session: ClientSession, _wire: _Wire) -> None:
        return

    with suppress(_NoAnswer, TemporarilyUnavailable):
        await _with_app((tenant_id, user_id, connector_id), nothing)


async def list_tools(tenant_id: str, user_id: str, connector_id: str) -> list[AppTool]:
    """The tools this person has in the app, without those an admin blocked."""
    connector = await service.offered_to(tenant_id, user_id, connector_id)
    try:
        return await _with_app(
            (tenant_id, user_id, connector_id), lambda session, _: _tools(session, connector)
        )
    except _NoAnswer as none:
        raise none.problem from None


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
    except _NoAnswer as none:
        raise none.problem from None
    if found is None:
        raise UnknownTool
    return found, answer


async def change(
    tenant_id: str,
    user_id: str,
    connector_id: str,
    tool: str,
    arguments: dict[str, Any],
    account: Account | None = None,
) -> Answer:
    """Call any tool, once. An error raised here means nothing was done. Given an
    ``account`` it is done in that one or not at all."""
    connector = await service.offered_to(tenant_id, user_id, connector_id)
    _allowed(connector, tool, arguments)
    try:
        return await _with_app(
            (tenant_id, user_id, connector_id),
            lambda session, wire: _call(session, wire, tool, arguments),
            account,
        )
    except _NoAnswer as none:
        if "tools/call" not in none.wire.statuses:
            raise none.problem from None
        status = none.wire.statuses["tools/call"]
    if status is not None and 300 <= status < 500 and status != 408:
        return Answer("failed", f"The app refused this ({status}).")
    return Answer("unknown")
