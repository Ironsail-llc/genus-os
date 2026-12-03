"""MCP Client — connect to external MCP servers during agent runs.

Supports two transports:

* **stdio** — subprocess communicating via JSON-RPC 2.0 over stdin/stdout
  with Content-Length framing per the MCP specification.
* **HTTP** — JSON-RPC 2.0 POST to an ``/_mcp`` endpoint with Bearer token
  auth and MCP-Session-Id tracking. The bearer token is either a static
  header or minted per OAuth 2.0 client_credentials (``auth`` on the config,
  see ``oauth_client_credentials.py``).

Business adapters (see ``adapters.py``) use this module to talk to external
MCP servers so their tools are available as first-class agent tools.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from robothor.engine.oauth_client_credentials import (
    OAuthClientCredentials,
    OAuthClientCredentialsTokenSource,
    OAuthTokenError,
    trusts_env_proxies,
)

logger = logging.getLogger(__name__)

# MCP 2026-07-28 (RC, locked 2026-05-21; final ships 2026-07-28) eliminates the
# initialize/initialized handshake and Mcp-Session-Id tracking — the core goes
# stateless ("any request can land on any server instance"). Per-server opt-in
# via McpServerConfig.protocol; legacy stays the untouched default until a
# server is known to have upgraded.
PROTOCOL_LEGACY = "legacy"
PROTOCOL_STATELESS = "2026-07-28"
_KNOWN_PROTOCOLS = (PROTOCOL_LEGACY, PROTOCOL_STATELESS)

#: Per-adapter budget for each of connect and ``tools/list`` during
#: registration. Each adapter gets its own, so a slow one costs its own tools.
ADAPTER_CONNECT_TIMEOUT_S = 5.0
#: How many adapters connect at once during registration.
ADAPTER_CONNECT_CONCURRENCY = 4
#: Longest a cached ``tools/list`` is served. An HTTP session never "drops",
#: so without an age limit a remote server that changed its tools would keep
#: its old list until the engine restarted.
TOOL_LIST_TTL_S = 600.0


@dataclass(frozen=True)
class McpServerConfig:
    """Configuration for a single external MCP server.

    For stdio transport, set *command*.  For HTTP transport, set *url* + *headers*.
    """

    name: str
    # stdio transport
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    # HTTP transport
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    # Optional OAuth client_credentials grant (http only). The minted token is
    # sent as ``Authorization: Bearer`` and overrides a static one in headers.
    auth: OAuthClientCredentials | None = None
    # Common
    timeout_seconds: int = 30
    # "legacy" (default, today's 2024-11-05 handshake+session behavior) or
    # "2026-07-28" (stateless — see PROTOCOL_STATELESS).
    protocol: str = PROTOCOL_LEGACY

    def __post_init__(self) -> None:
        if self.protocol not in _KNOWN_PROTOCOLS:
            logger.warning(
                "MCP server '%s' has unrecognized protocol %r (expected one of %s); "
                "treating as legacy",
                self.name,
                self.protocol,
                _KNOWN_PROTOCOLS,
            )

    @property
    def transport(self) -> str:
        return "http" if self.url else "stdio"

    @property
    def stateless(self) -> bool:
        return self.protocol == PROTOCOL_STATELESS


class McpClientSession:
    """Manages a single stdio-based MCP server connection."""

    def __init__(self, config: McpServerConfig) -> None:
        self.config = config
        self._process: asyncio.subprocess.Process | None = None
        self._request_id: int = 0
        self._lock = asyncio.Lock()
        self._initialized = False
        # Bumped whenever the session's server-side state is thrown away, so a
        # tool list fetched before that is never served after it.
        self._epoch = 0
        # True from the moment a request goes onto the pipe until its response
        # has been read. Still True with the lock free means a request was
        # abandoned mid-flight and its answer will be misread by the next one.
        self._desynced = False

    def out_of_step(self) -> bool:
        """A request was written and abandoned; the pipe cannot be trusted."""
        return self._desynced and not self._lock.locked()

    async def start(self) -> None:
        """Start the MCP server subprocess.

        The child's environment is the scrubbed one plus the server's OWN
        declared ``env``. It used to be ``{**os.environ, **config.env}`` — the
        engine's entire environment, ~50 credentials, held for the LIFE of the
        engine by every configured stdio server, and readable out of procfs
        because ``PR_SET_DUMPABLE`` does not survive ``execve``.

        ``config.env`` is precisely where an MCP server's own credentials go, so
        nothing else in the engine's environment is its business.
        """
        from robothor.engine.exec_env import build_exec_env

        env = {
            **build_exec_env(agent_id=f"mcp:{self.config.name}", mode=None).env,
            **self.config.env,
        }
        self._process = await asyncio.create_subprocess_exec(
            *self.config.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        logger.info("MCP server '%s' started (pid=%d)", self.config.name, self._process.pid)

    async def stop(self) -> None:
        """Stop the MCP server subprocess."""
        if self._process and self._process.returncode is None:
            self._process.terminate()
            try:
                await asyncio.wait_for(self._process.wait(), timeout=5)
            except TimeoutError:
                self._process.kill()
            logger.info("MCP server '%s' stopped", self.config.name)
        self._process = None
        self._initialized = False
        self._epoch += 1

    async def _send_request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """Send a JSON-RPC 2.0 request and read the response."""
        if not self._process or not self._process.stdin or not self._process.stdout:
            raise RuntimeError(f"MCP server '{self.config.name}' not running")

        async with self._lock:
            # A request abandoned before this one got the lock left its answer
            # unread; sending now would read that answer as ours and hide the
            # fault. Refuse, leaving the flag set so the pool restarts the
            # session (McpClientPool._get_session_locked).
            if self._desynced:
                raise RuntimeError(f"MCP server '{self.config.name}': pipe out of step")
            self._request_id += 1
            request = {
                "jsonrpc": "2.0",
                "id": self._request_id,
                "method": method,
            }
            if params is not None:
                request["params"] = params

            payload = json.dumps(request)
            header = f"Content-Length: {len(payload)}\r\n\r\n"
            self._desynced = True
            self._process.stdin.write(header.encode() + payload.encode())
            await self._process.stdin.drain()

            # Read response with Content-Length framing
            response = await asyncio.wait_for(
                self._read_response(),
                timeout=self.config.timeout_seconds,
            )
            self._desynced = False

            if "error" in response:
                err = response["error"]
                raise RuntimeError(f"MCP error {err.get('code', '?')}: {err.get('message', '')}")

            return response.get("result")

    async def _read_response(self) -> dict[str, Any]:
        """Read a JSON-RPC response with Content-Length framing."""
        assert self._process and self._process.stdout

        # Read headers until empty line
        content_length = 0
        while True:
            line = await self._process.stdout.readline()
            if not line or line == b"\r\n" or line == b"\n":
                break
            if line.lower().startswith(b"content-length:"):
                content_length = int(line.split(b":")[1].strip())

        if content_length <= 0:
            raise RuntimeError("Invalid Content-Length in MCP response")

        data = await self._process.stdout.readexactly(content_length)
        result: dict[str, Any] = json.loads(data)
        return result

    async def initialize(self) -> dict[str, Any]:
        """Send the initialize handshake."""
        result: dict[str, Any] = await self._send_request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "robothor", "version": "1.0"},
            },
        )
        # Send initialized notification
        if self._process and self._process.stdin:
            notif = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
            header = f"Content-Length: {len(notif)}\r\n\r\n"
            self._process.stdin.write(header.encode() + notif.encode())
            await self._process.stdin.drain()
        self._initialized = True
        return result

    async def _ensure_initialized(self) -> None:
        # Stateless (2026-07-28) servers have no initialize/initialized
        # handshake at all — never gate on it.
        if self.config.stateless:
            return
        if not self._initialized:
            await self.initialize()

    async def list_tools(self) -> list[dict[str, Any]]:
        """List tools available on this MCP server."""
        await self._ensure_initialized()
        result = await self._send_request("tools/list")
        return result.get("tools", []) if result else []

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """Call a tool on this MCP server."""
        await self._ensure_initialized()
        return await self._send_request(
            "tools/call",
            {
                "name": name,
                "arguments": arguments,
            },
        )

    async def list_resources(self) -> list[dict[str, Any]]:
        """List resources available on this MCP server."""
        await self._ensure_initialized()
        result = await self._send_request("resources/list")
        return result.get("resources", []) if result else []

    async def read_resource(self, uri: str) -> Any:
        """Read a resource from this MCP server."""
        await self._ensure_initialized()
        return await self._send_request("resources/read", {"uri": uri})


class McpAuthError(RuntimeError):
    """An http MCP server's OAuth token could not be minted or was refused.

    Raised rather than returned so discovery never caches it as "no tools".
    The message never carries the client secret or a token.
    """


class McpHttpStatusError(RuntimeError):
    """An OAuth http MCP server answered outside 2xx; the body is not kept.

    *session_expired* is the client's own reading of the status (a 404 to a
    request that carried a session id), never anything the server's JSON
    said, so no response body can make a tool call run again.
    """

    def __init__(
        self, message: str, *, session_expired: bool = False, session_id: str | None = None
    ) -> None:
        super().__init__(message)
        self.session_expired = session_expired
        #: The engine-granted session id the failed request carried, if any.
        self.session_id = session_id


class McpHttpSession:
    """Manages a single HTTP-based MCP server connection.

    Supports Bearer token auth (static or OAuth client_credentials),
    MCP-Session-Id tracking, and auto-recovery on session expiration.

    *transport* is the httpx transport seam, for tests; it serves both the MCP
    endpoint and the token endpoint.
    """

    def __init__(
        self,
        config: McpServerConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self._session_id: str | None = None
        self._initialized = False
        self._request_id: int = 0
        self._transport = transport
        self._token_source = (
            OAuthClientCredentialsTokenSource(config.auth, transport=transport)
            if config.auth is not None
            else None
        )
        self._epoch = 0
        self._handshake_lock = asyncio.Lock()
        # One client per endpoint, so requests
        # share its connection pool instead of paying a TCP and TLS handshake
        # each. Closed by stop().
        self._client: Any = None

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    async def _send(self, message: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            **self.config.headers,
        }
        if self.config.stateless:
            # RC pattern: the version rides a header on every request instead
            # of a negotiated (and now-eliminated) initialize handshake.
            headers["MCP-Protocol-Version"] = PROTOCOL_STATELESS
        # The engine-granted session id this request carries, captured now: by
        # the time the response arrives another caller may have renewed it.
        granted = None if self.config.stateless else self._session_id
        if granted:
            headers["Mcp-Session-Id"] = granted

        try:
            r, token = await self._post(headers, message)
            if r.status_code == 401 and self._token_source is not None:
                # One recovery: the server may have revoked or rotated the
                # token before its expiry. A second 401 is a real refusal.
                logger.info(
                    "MCP server '%s' answered 401; re-minting the token once", self.config.name
                )
                self._token_source.forget(token)
                r, token = await self._post(headers, message)
                if r.status_code == 401:
                    self._token_source.forget(token)
        except OAuthTokenError as exc:
            logger.warning("MCP server '%s': %s", self.config.name, exc)
            raise McpAuthError(
                f"MCP server '{self.config.name}' authentication failed: {exc}"
            ) from None

        if self._token_source is not None and not 200 <= r.status_code < 300:
            # Status only: a server may echo the presented bearer in its body.
            # A refusal raises, so discovery does not cache it as "no tools".
            status_only = f"MCP server '{self.config.name}' answered HTTP {r.status_code}"
            if r.status_code in (401, 403):
                raise McpAuthError(status_only)
            # Raised, not returned: the expiry signal is carried on the
            # exception, so neither a body nor the adapter's name decides it.
            # A 404 to a request that carried a session id means that session
            # is gone (MCP streamable HTTP).
            # Only a session this client was granted can expire: never a
            # stateless adapter, nor a session header configured in `headers:`.
            raise McpHttpStatusError(
                status_only,
                session_expired=r.status_code == 404 and granted is not None,
                session_id=granted,
            )

        if not self.config.stateless and (sid := r.headers.get("Mcp-Session-Id")):
            self._session_id = sid

        content_type = r.headers.get("content-type", "")
        if "application/json" in content_type or "text/json" in content_type:
            return r.json()  # type: ignore[no-any-return]
        text = r.text
        try:
            return json.loads(text)  # type: ignore[no-any-return]
        except (json.JSONDecodeError, ValueError):
            return {"error": f"Unexpected response ({r.status_code}): {text[:200]}"}

    async def _post(
        self, headers: dict[str, str], message: dict[str, Any]
    ) -> tuple[httpx.Response, str | None]:
        """POST *message*; the response and the minted token it carried, if any."""
        request_headers = dict(headers)
        token: str | None = None
        if self._token_source is not None:
            # Drop a static Authorization of any case, so the minted bearer is
            # the only one sent.
            for key in [k for k in request_headers if k.lower() == "authorization"]:
                del request_headers[key]
            token = await self._token_source.token()
            request_headers["Authorization"] = f"Bearer {token}"
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=float(self.config.timeout_seconds),
                transport=self._transport,
                # A plaintext OAuth URL (loopback only) never goes via a proxy.
                trust_env=self._token_source is None or trusts_env_proxies(self.config.url),
            )
        response: httpx.Response = await self._client.post(
            self.config.url, headers=request_headers, json=message
        )
        return response, token

    async def start(self) -> None:
        """No-op for HTTP — connection is stateless per-request."""

    async def stop(self) -> None:
        """Reset session state and close the shared client, if any."""
        self._session_id = None
        self._initialized = False
        self._epoch += 1
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    async def initialize(self) -> dict[str, Any]:
        """Send the MCP initialize handshake.

        A handshake that fails drops any session id it was granted, so the
        next attempt starts a new session instead of presenting a rejected one.
        """
        try:
            return await self._initialize()
        except (McpAuthError, McpHttpStatusError):
            self._session_id = None
            raise

    async def _initialize(self) -> dict[str, Any]:
        result: dict[str, Any] = await self._send(
            {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "robothor-engine", "version": "1.0.0"},
                },
            }
        )
        await self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._initialized = True
        return result

    async def _ensure_initialized(self) -> None:
        # Stateless (2026-07-28) servers have no initialize/initialized
        # handshake at all — never gate on it.
        if self.config.stateless:
            return
        if self._initialized:
            return
        # One handshake at a time on a pooled session, re-checked under the
        # lock, so one caller's failure cannot undo another's session.
        async with self._handshake_lock:
            if not self._initialized:
                await self.initialize()

    async def list_tools(self) -> list[dict[str, Any]]:
        """List tools available on this MCP server."""
        await self._ensure_initialized()
        result = await self._send({"jsonrpc": "2.0", "id": self._next_id(), "method": "tools/list"})
        tools = result.get("result", {}).get("tools", [])
        return tools or []

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """Call a tool, with auto-recovery on session expiration.

        An OAuth failure is an error result here, at the tool-call boundary;
        discovery (``list_tools``) lets it raise so it is never cached.
        """
        try:
            return await self._call_tool(name, arguments)
        except (McpAuthError, McpHttpStatusError) as exc:
            return {"error": str(exc)}

    async def _call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        await self._ensure_initialized()
        expired = renewed = False
        try:
            result = await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": self._next_id(),
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments or {}},
                }
            )
        except McpHttpStatusError as exc:
            if not exc.session_expired or self.config.stateless:
                raise
            expired, result = True, {}
            # Another caller may already have renewed the session this request
            # carried; then retry on the renewal instead of discarding it.
            renewed = self._session_id != exc.session_id
        # Auto-recover from expired MCP sessions — stateless servers have no
        # session to expire, so any error there is just a plain error.
        if not self.config.stateless and (expired or self._is_session_error(result)):
            if not (expired and renewed):
                self._session_id = None
                self._initialized = False
                self._epoch += 1
            await self._ensure_initialized()
            result = await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": self._next_id(),
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments or {}},
                }
            )
        if "error" in result:
            err = result["error"]
            return {"error": err.get("message", str(err)) if isinstance(err, dict) else str(err)}
        return self._extract_content(result)

    async def list_resources(self) -> list[dict[str, Any]]:
        """List resources available on this MCP server."""
        await self._ensure_initialized()
        result = await self._send(
            {"jsonrpc": "2.0", "id": self._next_id(), "method": "resources/list"}
        )
        resources: list[dict[str, Any]] = result.get("result", {}).get("resources", [])
        return resources

    async def read_resource(self, uri: str) -> Any:
        """Read a resource from this MCP server."""
        # An OAuth failure raises, so the caller reports it as a failed read
        # rather than as a result that happens to contain an error.
        await self._ensure_initialized()
        return await self._send(
            {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "resources/read",
                "params": {"uri": uri},
            }
        )

    @staticmethod
    def _is_session_error(result: dict[str, Any]) -> bool:
        err = result.get("error", "")
        if isinstance(err, dict):
            err = err.get("message", "")
        return isinstance(err, str) and "session" in err.lower()

    @staticmethod
    def _extract_content(result: dict[str, Any]) -> dict[str, Any]:
        """Extract tool result content from MCP response."""
        content = result.get("result", {}).get("content", [])
        if content and content[0].get("type") == "text":
            try:
                return json.loads(content[0]["text"])  # type: ignore[no-any-return]
            except (json.JSONDecodeError, KeyError):
                return {"text": content[0].get("text", "")}
        return result.get("result", {})  # type: ignore[no-any-return]


class McpClientPool:
    """Pool of MCP client sessions, keyed by server name."""

    def __init__(self) -> None:
        self._sessions: dict[str, McpClientSession | McpHttpSession] = {}
        self._configs: dict[str, McpServerConfig] = {}
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._tool_cache: dict[str, _ToolListEntry] = {}
        self._retiring: set[asyncio.Task[None]] = set()

    def register(self, config: McpServerConfig) -> None:
        """Register an MCP server configuration (auto-detects transport)."""
        self._configs[config.name] = config

    async def get_session(self, server_name: str) -> McpClientSession | McpHttpSession:
        """Get or create a session for the named MCP server.

        Creation is serialised per server, so a pre-warm and a run asking at
        the same moment share one stdio process instead of spawning two.
        """
        lock = self._session_locks.setdefault(server_name, asyncio.Lock())
        async with lock:
            return await self._get_session_locked(server_name)

    def _retire(self, server_name: str, session: McpClientSession | McpHttpSession) -> None:
        """Drop a session that can no longer be trusted and stop it in the background.

        A stdio request abandoned after it was written leaves its response
        unread on the pipe, and the next request would read it as its own
        answer (:meth:`McpClientSession.out_of_step`). A session built from a
        config that has since changed runs the old command. Neither is reused.
        """
        if self._sessions.get(server_name) is session:
            del self._sessions[server_name]
        self._tool_cache.pop(server_name, None)
        session._epoch += 1
        task = asyncio.get_running_loop().create_task(session.stop())
        self._retiring.add(task)
        task.add_done_callback(self._retiring.discard)

    async def _get_session_locked(self, server_name: str) -> McpClientSession | McpHttpSession:
        existing = self._sessions.get(server_name)
        if existing is not None and existing.config != self._configs.get(server_name):
            logger.info("MCP server '%s': config changed, restarting its session", server_name)
            self._retire(server_name, existing)
        elif isinstance(existing, McpClientSession) and existing.out_of_step():
            logger.info(
                "MCP server '%s': a request was abandoned mid-flight, restarting", server_name
            )
            self._retire(server_name, existing)
        if server_name in self._sessions:
            session = self._sessions[server_name]
            # For stdio sessions, check if process is still alive
            if isinstance(session, McpClientSession):
                if session._process and session._process.returncode is None:
                    return session
                del self._sessions[server_name]
            else:
                return session  # HTTP sessions are always valid

        config = self._configs.get(server_name)
        if not config:
            raise ValueError(f"MCP server '{server_name}' not configured")

        if config.transport == "http":
            session = McpHttpSession(config)
        else:
            session = McpClientSession(config)
        await session.start()
        self._sessions[server_name] = session
        return session

    async def list_tools_cached(
        self, server_name: str, *, refresh: bool = False
    ) -> list[dict[str, Any]]:
        """The server's ``tools/list``, cached for the life of its session.

        A list is served again only while the session object, its epoch (a
        stop or an HTTP session reset bumps it), the server's registered
        config and the plugin generation are all the ones it was fetched
        under, and for at most ``TOOL_LIST_TTL_S``; ``refresh=True`` always
        refetches.
        """
        session = await self.get_session(server_name)

        from robothor.plugins import generation

        key = (session._epoch, self._configs.get(server_name), generation())
        entry = self._tool_cache.get(server_name)
        if (
            not refresh
            and entry
            and entry.session is session
            and entry.key == key
            and time.monotonic() - entry.fetched_at < TOOL_LIST_TTL_S
        ):
            logger.debug("MCP server '%s': tool list served from cache", server_name)
            return list(entry.tools)
        try:
            tools = await session.list_tools()
        except BaseException:
            # Timed out, cancelled or failed: nothing is cached. The session is
            # retired only when this left its pipe out of step — a list that
            # merely waited behind another run's call wrote nothing, and an
            # HTTP request leaves nothing unread, so both stay.
            if isinstance(session, McpClientSession) and session.out_of_step():
                self._retire(server_name, session)
            raise
        self._tool_cache[server_name] = _ToolListEntry(
            session=session, key=key, tools=list(tools), fetched_at=time.monotonic()
        )
        return tools

    def list_servers(self) -> list[dict[str, Any]]:
        """List configured servers with status."""
        result = []
        for name, config in self._configs.items():
            session = self._sessions.get(name)
            if isinstance(session, McpClientSession):
                running = bool(session._process and session._process.returncode is None)
            else:
                running = session is not None  # HTTP sessions are always "running"
            result.append(
                {
                    "name": name,
                    "transport": config.transport,
                    "command": config.command or None,
                    "url": config.url or None,
                    "running": running,
                    "initialized": bool(session and session._initialized) if session else False,
                    "protocol": config.protocol,
                }
            )
        return result

    async def shutdown(self) -> None:
        """Stop all MCP server sessions."""
        # Snapshot first: stop() awaits, and a late get_session may insert.
        sessions = list(self._sessions.values())
        self._sessions.clear()
        self._tool_cache.clear()
        for session in sessions:
            try:
                await session.stop()
            except Exception as e:
                logger.warning("Failed to stop MCP session: %s", e)
        if self._retiring:
            await asyncio.gather(*self._retiring, return_exceptions=True)


@dataclass
class _ToolListEntry:
    session: McpClientSession | McpHttpSession
    key: tuple[Any, ...]
    tools: list[dict[str, Any]]
    fetched_at: float


# Singleton
_pool: McpClientPool | None = None


def get_mcp_client_pool() -> McpClientPool:
    """Get or create the singleton MCP client pool."""
    global _pool
    if _pool is None:
        _pool = McpClientPool()
    return _pool


def configure_mcp_servers(servers: list[dict[str, Any]]) -> None:
    """Configure MCP servers from agent manifest data or adapter configs."""
    pool = get_mcp_client_pool()
    for srv in servers:
        name = srv.get("name", "")
        if not name:
            continue
        pool.register(
            McpServerConfig(
                name=name,
                command=srv.get("command", []),
                env=srv.get("env", {}),
                url=srv.get("url", ""),
                headers=srv.get("headers", {}),
                timeout_seconds=srv.get("timeout_seconds", 30),
                protocol=srv.get("protocol", PROTOCOL_LEGACY),
            )
        )


def register_adapter(adapter: Any) -> None:
    """Register a single AdapterConfig in the MCP client pool."""
    pool = get_mcp_client_pool()
    protocol = getattr(adapter, "protocol", PROTOCOL_LEGACY)
    if adapter.transport == "http":
        pool.register(
            McpServerConfig(
                name=adapter.name,
                url=adapter.url,
                headers=dict(adapter.headers),
                auth=getattr(adapter, "auth", None),
                timeout_seconds=adapter.timeout_seconds,
                protocol=protocol,
            )
        )
    else:
        pool.register(
            McpServerConfig(
                name=adapter.name,
                command=list(adapter.command),
                env=dict(adapter.env),
                timeout_seconds=adapter.timeout_seconds,
                protocol=protocol,
            )
        )


async def fetch_adapter_tools(
    adapter: Any, pool: McpClientPool | None = None
) -> list[dict[str, Any]]:
    """Connect to one adapter and return its tool list, each step under its own timeout."""
    pool = pool or get_mcp_client_pool()
    await asyncio.wait_for(pool.get_session(adapter.name), timeout=ADAPTER_CONNECT_TIMEOUT_S)
    return await asyncio.wait_for(
        pool.list_tools_cached(adapter.name), timeout=ADAPTER_CONNECT_TIMEOUT_S
    )


async def gather_adapter_tools(
    adapters: list[Any], pool: McpClientPool | None = None
) -> list[list[dict[str, Any]] | BaseException]:
    """``fetch_adapter_tools`` for every adapter, concurrently and bounded.

    Results come back in adapter order, an exception in place of a list for
    each one that failed, so a caller applies them deterministically.
    """
    pool = pool or get_mcp_client_pool()
    sem = asyncio.Semaphore(ADAPTER_CONNECT_CONCURRENCY)

    async def _one(adapter: Any) -> list[dict[str, Any]]:
        async with sem:
            return await fetch_adapter_tools(adapter, pool)

    return await asyncio.gather(*(_one(a) for a in adapters), return_exceptions=True)


async def prewarm_adapter_sessions(adapters: list[Any]) -> dict[str, int]:
    """Open each adapter's session and cache its tool list. ``{name: tool count}``.

    The integrity check runs first, exactly as at registration: an unverified
    stdio binary is never spawned. Failures are logged and skipped; the run
    that needs the adapter tries again under the registry's backoff.
    """
    from robothor.engine.adapters import verify_adapter_integrity

    admitted = []
    for adapter in adapters:
        ok, reason = verify_adapter_integrity(adapter)
        if not ok:
            logger.error(
                "Adapter '%s' not pre-warmed — integrity check failed: %s", adapter.name, reason
            )
            continue
        register_adapter(adapter)
        admitted.append(adapter)

    warmed: dict[str, int] = {}
    for adapter, result in zip(admitted, await gather_adapter_tools(admitted), strict=True):
        if isinstance(result, BaseException):
            logger.warning("Adapter '%s' pre-warm failed: %s", adapter.name, result)
        else:
            warmed[adapter.name] = len(result)
    return warmed
