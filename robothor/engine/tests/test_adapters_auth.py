"""``auth: {type: oauth_client_credentials, ...}`` on http MCP adapters.

Two halves: the YAML is parsed (and refused when it cannot be honoured), and
the http session mints a bearer token, sends it on every request, and recovers
once from a 401. The HTTP side is faked with ``httpx.MockTransport`` serving
both the token endpoint and the MCP endpoint.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from robothor.engine import adapters
from robothor.engine.adapters import _parse_adapter
from robothor.engine.mcp_client import (
    McpAuthError,
    McpClientPool,
    McpHttpSession,
    McpHttpStatusError,
    McpServerConfig,
    register_adapter,
)
from robothor.engine.oauth_client_credentials import OAuthClientCredentials

TOKEN_URL = "https://auth.example.com/oauth/token"
MCP_URL = "https://mcp.example.com/_mcp"


@pytest.fixture(autouse=True)
def _no_core_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapters, "_core_tool_names", lambda: frozenset())


def _adapter_yaml(**auth_overrides: Any) -> dict[str, Any]:
    auth: dict[str, Any] = {
        "type": "oauth_client_credentials",
        "token_url": "${TOKEN_URL}",
        "client_id": "${CLIENT_ID}",
        "client_secret": "${CLIENT_SECRET}",
        "scope": "platform:read",
    }
    auth.update(auth_overrides)
    return {
        "name": "platform",
        "transport": "http",
        "url": MCP_URL,
        "headers": {"X-Static": "kept"},
        "auth": auth,
    }


@pytest.fixture
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TOKEN_URL", TOKEN_URL)
    monkeypatch.setenv("CLIENT_ID", "client-123")
    monkeypatch.setenv("CLIENT_SECRET", "the-secret")


# ── Parsing ──────────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("_env")
class TestParseAuth:
    def test_resolves_env_vars_like_headers(self):
        adapter = _parse_adapter(_adapter_yaml())

        assert adapter is not None
        assert adapter.auth == OAuthClientCredentials(
            token_url=TOKEN_URL,
            client_id="client-123",
            client_secret="the-secret",
            scope="platform:read",
        )
        assert adapter.headers == {"X-Static": "kept"}

    def test_no_auth_block_means_no_auth(self):
        data = _adapter_yaml()
        del data["auth"]
        adapter = _parse_adapter(data)
        assert adapter is not None
        assert adapter.auth is None

    def test_scope_is_optional(self):
        data = _adapter_yaml()
        del data["auth"]["scope"]
        adapter = _parse_adapter(data)
        assert adapter is not None and adapter.auth is not None
        assert adapter.auth.scope == ""

    def test_unknown_auth_type_refuses_the_adapter_with_reason(self, caplog):
        with caplog.at_level("WARNING", logger="robothor.engine.adapters"):
            adapter = _parse_adapter(_adapter_yaml(type="magic_link"))

        assert adapter is None
        assert any("platform" in r.message and "magic_link" in r.message for r in caplog.records)

    def test_non_mapping_auth_is_refused(self):
        data = _adapter_yaml()
        data["auth"] = "oauth_client_credentials"
        assert _parse_adapter(data) is None

    @pytest.mark.parametrize("missing", ["token_url", "client_id", "client_secret"])
    def test_missing_required_field_is_refused(self, missing, caplog):
        data = _adapter_yaml()
        del data["auth"][missing]
        with caplog.at_level("WARNING", logger="robothor.engine.adapters"):
            assert _parse_adapter(data) is None
        assert any(missing in r.message for r in caplog.records)

    def test_unset_env_var_for_secret_is_refused(self, monkeypatch, caplog):
        monkeypatch.delenv("CLIENT_SECRET")
        with caplog.at_level("WARNING", logger="robothor.engine.adapters"):
            assert _parse_adapter(_adapter_yaml()) is None
        assert any("client_secret" in r.message for r in caplog.records)

    def test_non_http_token_url_is_refused(self):
        assert _parse_adapter(_adapter_yaml(token_url="file:///etc/passwd")) is None

    def test_explicitly_empty_auth_block_is_refused(self):
        # `auth:` with no value is a declared block the engine cannot honour,
        # not an omitted one: it must not load as an unauthenticated adapter.
        data = _adapter_yaml()
        data["auth"] = None
        assert _parse_adapter(data) is None

    def test_plaintext_remote_token_url_is_refused(self):
        assert _parse_adapter(_adapter_yaml(token_url="http://auth.example.com/token")) is None

    def test_plaintext_remote_mcp_url_is_refused_with_auth(self):
        data = _adapter_yaml()
        data["url"] = "http://mcp.example.com/_mcp"
        assert _parse_adapter(data) is None

    @pytest.mark.parametrize(
        "host", ["localhost.attacker.example", "127.0.0.1.attacker.example", "10.0.0.5"]
    )
    def test_plaintext_lookalike_or_private_host_is_refused(self, host):
        assert _parse_adapter(_adapter_yaml(token_url=f"http://{host}/token")) is None

    @pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
    def test_plaintext_loopback_is_allowed(self, host):
        data = _adapter_yaml(token_url=f"http://{host}:8080/token")
        data["url"] = f"http://{host}:9000/_mcp"
        adapter = _parse_adapter(data)
        assert adapter is not None and adapter.auth is not None

    def test_plaintext_url_without_auth_is_unchanged(self):
        data = _adapter_yaml()
        del data["auth"]
        data["url"] = "http://mcp.example.com/_mcp"
        assert _parse_adapter(data) is not None

    def test_auth_on_a_stdio_adapter_is_refused(self):
        data = _adapter_yaml()
        data["transport"] = "stdio"
        data["command"] = ["node", "server.mjs"]
        assert _parse_adapter(data) is None

    def test_refusal_never_logs_the_secret(self, caplog):
        with caplog.at_level("WARNING", logger="robothor.engine.adapters"):
            _parse_adapter(_adapter_yaml(type="nope"))
        assert "the-secret" not in caplog.text

    def test_adapter_repr_hides_the_secret(self):
        adapter = _parse_adapter(_adapter_yaml())
        assert "the-secret" not in repr(adapter)

    def test_register_adapter_threads_auth_into_the_pool(self, monkeypatch):
        import robothor.engine.mcp_client as mcp_client_mod

        pool = McpClientPool()
        monkeypatch.setattr(mcp_client_mod, "_pool", pool)
        adapter = _parse_adapter(_adapter_yaml())
        register_adapter(adapter)

        config = pool._configs["platform"]
        assert config.auth == adapter.auth  # type: ignore[union-attr]
        assert config.headers == {"X-Static": "kept"}


# ── Session behaviour ────────────────────────────────────────────────────────


class _Server:
    """Token endpoint + MCP endpoint behind one MockTransport."""

    def __init__(self, mcp_statuses: list[int] | None = None) -> None:
        self.mints = 0
        self.mcp_requests: list[httpx.Request] = []
        self._mcp_statuses = list(mcp_statuses or [])

    def handler(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            self.mints += 1
            form = parse_qs(request.content.decode())
            assert form["grant_type"] == ["client_credentials"]
            return httpx.Response(
                200, json={"access_token": f"tok-{self.mints}", "expires_in": 3600}
            )
        self.mcp_requests.append(request)
        status = self._mcp_statuses.pop(0) if self._mcp_statuses else 200
        if status != 200:
            return httpx.Response(status, json={"error": "unauthorized"})
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body.get("id"),
                "result": {"content": [{"type": "text", "text": json.dumps({"ok": True})}]},
            },
        )


def _session(server: _Server) -> McpHttpSession:
    config = McpServerConfig(
        name="platform",
        url=MCP_URL,
        headers={"X-Static": "kept"},
        protocol="2026-07-28",
        auth=OAuthClientCredentials(
            token_url=TOKEN_URL, client_id="client-123", client_secret="the-secret"
        ),
    )
    return McpHttpSession(config, transport=httpx.MockTransport(server.handler))


class TestSessionAuth:
    async def test_sends_bearer_token_and_static_headers(self):
        server = _Server()
        session = _session(server)

        result = await session.call_tool("search_actions", {"query": "x"})

        assert result == {"ok": True}
        request = server.mcp_requests[0]
        assert request.headers["Authorization"] == "Bearer tok-1"
        assert request.headers["X-Static"] == "kept"

    async def test_token_is_cached_across_requests(self):
        server = _Server()
        session = _session(server)

        await session.call_tool("a", {})
        await session.call_tool("b", {})

        assert server.mints == 1
        assert [r.headers["Authorization"] for r in server.mcp_requests] == [
            "Bearer tok-1",
            "Bearer tok-1",
        ]

    async def test_single_401_forgets_remints_and_retries_once(self):
        server = _Server(mcp_statuses=[401, 200])
        session = _session(server)

        result = await session.call_tool("a", {})

        assert result == {"ok": True}
        assert server.mints == 2
        assert [r.headers["Authorization"] for r in server.mcp_requests] == [
            "Bearer tok-1",
            "Bearer tok-2",
        ]

    async def test_second_401_is_not_retried_again(self):
        server = _Server(mcp_statuses=[401, 401, 200])
        session = _session(server)

        result = await session.call_tool("a", {})

        assert "error" in result
        assert len(server.mcp_requests) == 2
        assert server.mints == 2

    async def test_token_endpoint_failure_is_reported_not_raised(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                return httpx.Response(401, json={"error": "invalid_client"})
            raise AssertionError("MCP endpoint must not be called without a token")

        config = McpServerConfig(
            name="platform",
            url=MCP_URL,
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=TOKEN_URL, client_id="c", client_secret="the-secret"
            ),
        )
        session = McpHttpSession(config, transport=httpx.MockTransport(handler))

        result = await session.call_tool("a", {})

        assert "invalid_client" in result["error"]
        assert "the-secret" not in result["error"]

    async def test_bearer_replaces_a_static_authorization_of_any_case(self):
        server = _Server()
        config = McpServerConfig(
            name="platform",
            url=MCP_URL,
            headers={"authorization": "Bearer stale-static", "X-Static": "kept"},
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=TOKEN_URL, client_id="client-123", client_secret="the-secret"
            ),
        )
        session = McpHttpSession(config, transport=httpx.MockTransport(server.handler))

        await session.call_tool("a", {})

        request = server.mcp_requests[0]
        assert request.headers.get_list("Authorization") == ["Bearer tok-1"]
        assert request.headers["X-Static"] == "kept"

    async def test_403_is_reported_by_status_only(self):
        server = _Server(mcp_statuses=[403])
        session = _session(server)

        result = await session.call_tool("a", {})

        assert result == {"error": "MCP server 'platform' answered HTTP 403"}

    async def test_late_401_does_not_evict_a_freshly_minted_token(self):
        # Two requests present tok-1 together. The first 401 re-mints tok-2 and
        # its retry succeeds; only then does the second 401 for tok-1 arrive,
        # and it must not evict tok-2.
        mints = 0
        rejected = 0
        both_sent = asyncio.Event()
        fresh_used = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal mints, rejected
            if str(request.url) == TOKEN_URL:
                mints += 1
                return httpx.Response(
                    200, json={"access_token": f"tok-{mints}", "expires_in": 3600}
                )
            if request.headers["Authorization"] == "Bearer tok-1":
                rejected += 1
                if rejected == 1:
                    await both_sent.wait()
                else:
                    both_sent.set()
                    await fresh_used.wait()
                return httpx.Response(401, json={"error": "revoked"})
            fresh_used.set()
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "result": {"content": [{"type": "text", "text": json.dumps({"ok": True})}]},
                },
            )

        config = McpServerConfig(
            name="platform",
            url=MCP_URL,
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=TOKEN_URL, client_id="client-123", client_secret="the-secret"
            ),
        )
        session = McpHttpSession(config, transport=httpx.MockTransport(handler))

        results = await asyncio.wait_for(
            asyncio.gather(session.call_tool("a", {}), session.call_tool("b", {})), timeout=5
        )

        assert results == [{"ok": True}, {"ok": True}]
        assert mints == 2

    async def test_no_auth_sends_no_authorization_header(self):
        server = _Server()
        config = McpServerConfig(name="plain", url=MCP_URL, protocol="2026-07-28")
        session = McpHttpSession(config, transport=httpx.MockTransport(server.handler))

        await session.call_tool("a", {})

        assert "Authorization" not in server.mcp_requests[0].headers
        assert server.mints == 0

    async def test_401_without_auth_is_not_retried(self):
        server = _Server(mcp_statuses=[401])
        config = McpServerConfig(name="plain", url=MCP_URL, protocol="2026-07-28")
        session = McpHttpSession(config, transport=httpx.MockTransport(server.handler))

        await session.call_tool("a", {})

        assert len(server.mcp_requests) == 1


class TestSessionNeverLeaksCredentials:
    """The client secret and a minted token reach neither a log line nor the
    error text an agent sees, on every failure path of the session."""

    SECRET = "the-client-secret-value"

    def _config(self) -> McpServerConfig:
        return McpServerConfig(
            name="platform",
            url=MCP_URL,
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=TOKEN_URL, client_id="client-123", client_secret=self.SECRET
            ),
        )

    async def test_token_endpoint_refusal(self, caplog):
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                return httpx.Response(
                    401,
                    json={"error": "invalid_client", "error_description": f"got {self.SECRET}"},
                )
            raise AssertionError("MCP endpoint must not be called without a token")

        session = McpHttpSession(self._config(), transport=httpx.MockTransport(handler))
        with caplog.at_level(logging.DEBUG):
            result = await session.call_tool("a", {})

        assert self.SECRET not in json.dumps(result)
        assert self.SECRET not in caplog.text

    async def test_token_endpoint_unreachable(self, caplog):
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                raise httpx.ConnectError(request.content.decode(), request=request)
            raise AssertionError("MCP endpoint must not be called without a token")

        session = McpHttpSession(self._config(), transport=httpx.MockTransport(handler))
        with caplog.at_level(logging.DEBUG):
            result = await session.call_tool("a", {})

        assert "error" in result
        assert self.SECRET not in json.dumps(result)
        assert self.SECRET not in caplog.text

    async def test_refused_token_is_not_echoed_back(self, caplog):
        # An MCP server that echoes the presented bearer in its 401 body: the
        # agent's error text must not carry the token.
        mints = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal mints
            if str(request.url) == TOKEN_URL:
                mints += 1
                return httpx.Response(
                    200, json={"access_token": f"minted-token-{mints}", "expires_in": 3600}
                )
            return httpx.Response(
                401, json={"error": f"rejected {request.headers['Authorization']}"}
            )

        session = McpHttpSession(self._config(), transport=httpx.MockTransport(handler))
        with caplog.at_level(logging.DEBUG):
            result = await session.call_tool("a", {})

        text = json.dumps(result)
        assert "error" in result
        assert "401" in text
        for leaked in ("minted-token-1", "minted-token-2", self.SECRET):
            assert leaked not in text
            assert leaked not in caplog.text

    async def test_successful_calls_log_no_credential(self, caplog):
        server = _Server()
        config = McpServerConfig(
            name="platform",
            url=MCP_URL,
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=TOKEN_URL, client_id="client-123", client_secret=self.SECRET
            ),
        )
        session = McpHttpSession(config, transport=httpx.MockTransport(server.handler))
        with caplog.at_level(logging.DEBUG):
            await session.call_tool("a", {})
            await session.list_tools()

        assert self.SECRET not in caplog.text
        assert "tok-1" not in caplog.text


class TestDiscoveryCache:
    """A token failure during discovery must not be cached as "no tools"."""

    async def test_token_failure_is_not_cached_as_an_empty_tool_list(self):
        token_up = False

        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                if not token_up:
                    return httpx.Response(503, json={"error": "temporarily_unavailable"})
                return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "result": {"tools": [{"name": "search_actions"}]},
                },
            )

        pool = McpClientPool()
        pool.register(
            McpServerConfig(
                name="platform",
                url=MCP_URL,
                protocol="2026-07-28",
                auth=OAuthClientCredentials(
                    token_url=TOKEN_URL, client_id="client-123", client_secret="the-secret"
                ),
            )
        )
        session = await pool.get_session("platform")
        session._transport = httpx.MockTransport(handler)  # type: ignore[union-attr]
        session._token_source._transport = session._transport  # type: ignore[union-attr]

        with pytest.raises(McpAuthError):
            await pool.list_tools_cached("platform")

        token_up = True
        tools = await pool.list_tools_cached("platform")
        assert [t["name"] for t in tools] == ["search_actions"]

    async def test_refused_token_during_discovery_raises(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
            return httpx.Response(401, json={"error": "unauthorized"})

        config = McpServerConfig(
            name="platform",
            url=MCP_URL,
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=TOKEN_URL, client_id="client-123", client_secret="the-secret"
            ),
        )
        session = McpHttpSession(config, transport=httpx.MockTransport(handler))

        with pytest.raises(McpAuthError):
            await session.list_tools()


class TestSessionLeakPathsBeyond401:
    """Every unsuccessful OAuth response, and every discovery failure, carries
    neither the client secret nor a minted token into logs or error text."""

    SECRET = "the-client-secret-value"
    TOKEN = "minted-bearer-value"

    def _session(self, mcp: Any) -> McpHttpSession:
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                return httpx.Response(200, json={"access_token": self.TOKEN, "expires_in": 3600})
            return mcp(request)

        config = McpServerConfig(
            name="platform",
            url=MCP_URL,
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=TOKEN_URL, client_id="client-123", client_secret=self.SECRET
            ),
        )
        return McpHttpSession(config, transport=httpx.MockTransport(handler))

    def _assert_clean(self, *texts: str) -> None:
        for text in texts:
            assert self.SECRET not in text
            assert self.TOKEN not in text

    @pytest.mark.parametrize("status", [403, 500])
    async def test_json_echo_of_the_bearer(self, status, caplog):
        session = self._session(
            lambda r: httpx.Response(status, json={"error": r.headers["Authorization"]})
        )
        with caplog.at_level(logging.DEBUG):
            result = await session.call_tool("a", {})
        assert str(status) in json.dumps(result)
        self._assert_clean(json.dumps(result), caplog.text)

    async def test_plain_text_echo_of_the_bearer(self, caplog):
        session = self._session(
            lambda r: httpx.Response(
                403,
                text=f"denied {r.headers['Authorization']}",
                headers={"content-type": "text/plain"},
            )
        )
        with caplog.at_level(logging.DEBUG):
            result = await session.call_tool("a", {})
        self._assert_clean(json.dumps(result), caplog.text)

    async def test_discovery_failure_text(self, caplog):
        session = self._session(
            lambda r: httpx.Response(401, json={"error": r.headers["Authorization"]})
        )
        with caplog.at_level(logging.DEBUG), pytest.raises(McpAuthError) as info:
            await session.list_tools()
        self._assert_clean(str(info.value), repr(info.value), caplog.text)

    async def test_token_endpoint_echoing_a_code_shaped_secret(self, caplog):
        code_shaped = "lowercasesecretvalue"

        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                return httpx.Response(401, json={"error": code_shaped})
            raise AssertionError("MCP endpoint must not be called without a token")

        config = McpServerConfig(
            name="platform",
            url=MCP_URL,
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=TOKEN_URL, client_id="client-123", client_secret=code_shaped
            ),
        )
        session = McpHttpSession(config, transport=httpx.MockTransport(handler))
        with caplog.at_level(logging.DEBUG):
            result = await session.call_tool("a", {})
        assert "error" in result
        assert code_shaped not in json.dumps(result)
        assert code_shaped not in caplog.text


def _legacy_oauth_session(handler: Any, name: str = "platform") -> McpHttpSession:
    config = McpServerConfig(
        name=name,
        url=MCP_URL,
        auth=OAuthClientCredentials(
            token_url=TOKEN_URL, client_id="client-123", client_secret="the-client-secret-value"
        ),
    )
    return McpHttpSession(config, transport=httpx.MockTransport(handler))


def _ok(request: httpx.Request, result: dict[str, Any], **headers: str) -> httpx.Response:
    body = json.loads(request.content)
    return httpx.Response(
        200, json={"jsonrpc": "2.0", "id": body.get("id"), "result": result}, headers=headers
    )


class TestLegacySessionRecovery:
    """Status-only errors must still carry the session-expiry signal, and only it."""

    async def test_expired_session_404_reinitializes_and_retries_once(self):
        sessions_issued = 0
        calls: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal sessions_issued
            if str(request.url) == TOKEN_URL:
                return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
            method = json.loads(request.content).get("method")
            sid = request.headers.get("Mcp-Session-Id")
            if method == "initialize":
                sessions_issued += 1
                return _ok(request, {}, **{"Mcp-Session-Id": f"s{sessions_issued}"})
            if method == "notifications/initialized":
                return httpx.Response(202)
            calls.append(sid)
            if sid == "s1":
                return httpx.Response(404, json={"error": "Session not found"})
            return _ok(request, {"content": [{"type": "text", "text": json.dumps({"ok": 1})}]})

        session = _legacy_oauth_session(handler)
        assert await session.call_tool("a", {}) == {"ok": 1}
        assert calls == ["s1", "s2"]
        assert sessions_issued == 2

    async def test_unrelated_500_is_not_replayed_even_if_the_name_says_session(self):
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            if str(request.url) == TOKEN_URL:
                return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
            method = json.loads(request.content).get("method")
            if method == "initialize":
                return _ok(request, {}, **{"Mcp-Session-Id": "s1"})
            if method == "notifications/initialized":
                return httpx.Response(202)
            calls += 1
            return httpx.Response(500, json={"error": "boom"})

        session = _legacy_oauth_session(handler, name="session-service")
        result = await session.call_tool("write_thing", {})
        assert result == {"error": "MCP server 'session-service' answered HTTP 500"}
        assert calls == 1

    async def test_repeated_404_reports_status_only_without_credentials(self, caplog):
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                return httpx.Response(
                    200, json={"access_token": "minted-bearer-value", "expires_in": 3600}
                )
            method = json.loads(request.content).get("method")
            if method == "initialize":
                return _ok(request, {}, **{"Mcp-Session-Id": "s1"})
            if method == "notifications/initialized":
                return httpx.Response(202)
            return httpx.Response(404, json={"error": request.headers["Authorization"]})

        session = _legacy_oauth_session(handler)
        with caplog.at_level(logging.DEBUG):
            result = await session.call_tool("a", {})
        assert result == {"error": "MCP server 'platform' answered HTTP 404"}
        for text in (json.dumps(result), caplog.text):
            assert "minted-bearer-value" not in text
            assert "the-client-secret-value" not in text


class TestServerJsonCannotTriggerReplay:
    """The session-expiry decision is the client's own; no field in a server's
    JSON can make a completed tool call run again."""

    @staticmethod
    def _handler(calls: list[int]) -> Any:
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
            body = json.loads(request.content)
            method = body.get("method")
            if method == "initialize":
                return _ok(request, {}, **{"Mcp-Session-Id": "s1"})
            if method == "notifications/initialized":
                return httpx.Response(202)
            calls.append(1)
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "result": {"content": [{"type": "text", "text": json.dumps({"done": 1})}]},
                    "_session_expired": True,
                },
            )

        return handler

    async def test_oauth_adapter_sends_a_write_once(self):
        calls: list[int] = []
        session = _legacy_oauth_session(self._handler(calls))
        assert await session.call_tool("write_thing", {}) == {"done": 1}
        assert len(calls) == 1

    async def test_static_header_adapter_sends_a_write_once(self):
        calls: list[int] = []
        config = McpServerConfig(name="plain", url=MCP_URL, headers={"X-Static": "kept"})
        session = McpHttpSession(config, transport=httpx.MockTransport(self._handler(calls)))
        assert await session.call_tool("write_thing", {}) == {"done": 1}
        assert len(calls) == 1


class TestReadResourceFailuresStayVisible:
    """A failed resource read reaches the agent and workflows as a top-level
    error, never as a completed step, and carries no credential."""

    @staticmethod
    def _pool_with(handler: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        import robothor.engine.mcp_client as mcp_client_mod

        config = McpServerConfig(
            name="platform",
            url=MCP_URL,
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=TOKEN_URL, client_id="client-123", client_secret="the-client-secret"
            ),
        )
        pool = McpClientPool()
        pool.register(config)
        pool._sessions["platform"] = McpHttpSession(config, transport=httpx.MockTransport(handler))
        monkeypatch.setattr(mcp_client_mod, "_pool", pool)

    async def _read(self) -> dict[str, Any]:
        from robothor.engine.tools.dispatch import ToolContext
        from robothor.engine.tools.handlers.mcp_client import _mcp_read_resource

        ctx = ToolContext(agent_id="assistant", run_id="run-1", tenant_id="test-tenant")
        return await _mcp_read_resource({"server_name": "platform", "uri": "res://x"}, ctx)

    @pytest.mark.parametrize("status", [403, 500])
    async def test_status_failure_is_a_top_level_error(self, status, monkeypatch, caplog):
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                return httpx.Response(
                    200, json={"access_token": "minted-bearer-value", "expires_in": 3600}
                )
            return httpx.Response(status, json={"error": request.headers["Authorization"]})

        self._pool_with(handler, monkeypatch)
        with caplog.at_level(logging.DEBUG):
            out = await self._read()

        assert "result" not in out
        assert f"answered HTTP {status}" in out["error"]
        for text in (json.dumps(out), caplog.text):
            assert "minted-bearer-value" not in text
            assert "the-client-secret" not in text

    async def test_token_failure_is_a_top_level_error(self, monkeypatch, caplog):
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                return httpx.Response(
                    401, json={"error": "invalid_client", "error_description": "the-client-secret"}
                )
            raise AssertionError("MCP endpoint must not be called without a token")

        self._pool_with(handler, monkeypatch)
        with caplog.at_level(logging.DEBUG):
            out = await self._read()

        assert "result" not in out
        assert "invalid_client" in out["error"]
        assert "the-client-secret" not in json.dumps(out)
        assert "the-client-secret" not in caplog.text


class TestHandshakeAndStatelessEdges:
    async def test_failed_handshake_drops_the_rejected_session_id(self):
        # The server grants s1, then restarts before notifications/initialized.
        inits: list[str | None] = []
        restarted = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal restarted
            if str(request.url) == TOKEN_URL:
                return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
            method = json.loads(request.content).get("method")
            sid = request.headers.get("Mcp-Session-Id")
            if method == "initialize":
                inits.append(sid)
                if sid is not None:
                    return httpx.Response(404, json={"error": "Session not found"})
                return _ok(request, {}, **{"Mcp-Session-Id": f"s{len(inits)}"})
            if method == "notifications/initialized":
                if not restarted:
                    restarted = True
                    return httpx.Response(404, json={"error": "Session not found"})
                return httpx.Response(202)
            return _ok(request, {"content": [{"type": "text", "text": json.dumps({"ok": 1})}]})

        session = _legacy_oauth_session(handler)
        first = await session.call_tool("a", {})
        assert "answered HTTP 404" in first["error"]

        assert await session.call_tool("a", {}) == {"ok": 1}
        assert inits == [None, None]

    async def test_stateless_404_with_a_static_session_header_is_an_error(self):
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            if str(request.url) == TOKEN_URL:
                return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
            calls += 1
            return httpx.Response(404, json={"error": "gone"})

        config = McpServerConfig(
            name="platform",
            url=MCP_URL,
            headers={"Mcp-Session-Id": "static"},
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=TOKEN_URL, client_id="client-123", client_secret="the-secret"
            ),
        )
        session = McpHttpSession(config, transport=httpx.MockTransport(handler))

        assert await session.call_tool("a", {}) == {
            "error": "MCP server 'platform' answered HTTP 404"
        }
        assert calls == 1

    async def test_server_error_during_discovery_is_not_cached(self):
        failing = True

        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
            if failing:
                return httpx.Response(500, json={"error": "boom"})
            return _ok(request, {"tools": [{"name": "search_actions"}]})

        config = McpServerConfig(
            name="platform",
            url=MCP_URL,
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=TOKEN_URL, client_id="client-123", client_secret="the-secret"
            ),
        )
        pool = McpClientPool()
        pool.register(config)
        pool._sessions["platform"] = McpHttpSession(config, transport=httpx.MockTransport(handler))

        with pytest.raises(McpHttpStatusError):
            await pool.list_tools_cached("platform")

        failing = False
        tools = await pool.list_tools_cached("platform")
        assert [t["name"] for t in tools] == ["search_actions"]


def _content(request: httpx.Request, payload: dict[str, Any]) -> httpx.Response:
    return _ok(request, {"content": [{"type": "text", "text": json.dumps(payload)}]})


class TestConcurrentSessionCallers:
    """Callers sharing one pooled legacy session must not undo each other's
    handshake or miss a renewal another caller already made."""

    async def test_overlapping_handshakes_with_one_failure_keep_the_session(self):
        inits = 0
        first_done = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal inits
            if str(request.url) == TOKEN_URL:
                return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
            method = json.loads(request.content).get("method")
            sid = request.headers.get("Mcp-Session-Id")
            if method == "initialize":
                inits += 1
                if inits == 2:
                    await first_done.wait()
                    return httpx.Response(503, json={"error": "busy"})
                await asyncio.sleep(0.01)  # still mid-handshake when the other caller looks
                return _ok(request, {}, **{"Mcp-Session-Id": "s1"})
            if method == "notifications/initialized":
                return httpx.Response(202)
            first_done.set()
            if sid != "s1":
                return httpx.Response(400, json={"error": "missing session"})
            return _content(request, {"ok": 1})

        session = _legacy_oauth_session(handler)
        results = await asyncio.wait_for(
            asyncio.gather(session.call_tool("a", {}), session.call_tool("b", {})), timeout=5
        )

        assert results == [{"ok": 1}, {"ok": 1}]
        assert inits == 1
        assert await session.call_tool("c", {}) == {"ok": 1}

    async def test_late_404_retries_on_the_renewed_session(self):
        inits = 0
        expired_404s = 0
        both_sent = asyncio.Event()
        renewed_used = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal inits, expired_404s
            if str(request.url) == TOKEN_URL:
                return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
            method = json.loads(request.content).get("method")
            sid = request.headers.get("Mcp-Session-Id")
            if method == "initialize":
                inits += 1
                return _ok(request, {}, **{"Mcp-Session-Id": f"s{inits}"})
            if method == "notifications/initialized":
                return httpx.Response(202)
            if sid == "s1":
                expired_404s += 1
                if expired_404s == 1:
                    await both_sent.wait()
                else:
                    both_sent.set()
                    await renewed_used.wait()
                return httpx.Response(404, json={"error": "Session not found"})
            renewed_used.set()
            return _content(request, {"ok": sid})

        session = _legacy_oauth_session(handler)
        await session.initialize()  # s1, which the server then forgets
        results = await asyncio.wait_for(
            asyncio.gather(session.call_tool("a", {}), session.call_tool("b", {})), timeout=5
        )

        assert results == [{"ok": "s2"}, {"ok": "s2"}]
        assert inits == 2


class TestRedirectsAreStatusOnly:
    @pytest.mark.parametrize("status", [301, 302, 307])
    async def test_redirect_body_echoing_the_bearer_is_not_passed_on(self, status, caplog):
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == TOKEN_URL:
                return httpx.Response(
                    200, json={"access_token": "minted-bearer-value", "expires_in": 3600}
                )
            return httpx.Response(
                status,
                json={"error": request.headers["Authorization"]},
                headers={"Location": "https://elsewhere.example.com/_mcp"},
            )

        config = McpServerConfig(
            name="platform",
            url=MCP_URL,
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=TOKEN_URL, client_id="client-123", client_secret="the-secret"
            ),
        )
        session = McpHttpSession(config, transport=httpx.MockTransport(handler))
        with caplog.at_level(logging.DEBUG):
            result = await session.call_tool("a", {})
        assert result == {"error": f"MCP server 'platform' answered HTTP {status}"}
        assert "minted-bearer-value" not in caplog.text


async def _start_loopback_server() -> tuple[asyncio.AbstractServer, int, list[str]]:
    """A real HTTP server on 127.0.0.1: token endpoint at /token, MCP elsewhere."""
    paths: list[str] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        length = 0
        for line in head.split("\r\n")[1:]:
            name, _, value = line.partition(":")
            if name.strip().lower() == "content-length":
                length = int(value.strip())
        body = await reader.readexactly(length) if length else b""
        path = head.split(" ", 2)[1]
        paths.append(path)
        if path == "/token":
            payload: dict[str, Any] = {"access_token": "tok", "expires_in": 3600}
        else:
            payload = {
                "jsonrpc": "2.0",
                "id": json.loads(body or b"{}").get("id"),
                "result": {"content": [{"type": "text", "text": json.dumps({"ok": 1})}]},
            }
        data = json.dumps(payload).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
            + data
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, paths


class TestPlaintextLoopbackIgnoresProxies:
    """A permitted plaintext loopback request must never be handed to an
    environment proxy, which would carry the secret or bearer off the host."""

    @pytest.fixture(autouse=True)
    def _proxy_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for var in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(var, raising=False)
        for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            monkeypatch.setenv(var, "http://proxy.invalid:3128")

    async def test_token_source_connects_directly(self):
        from robothor.engine.oauth_client_credentials import OAuthClientCredentialsTokenSource

        server, port, paths = await _start_loopback_server()
        try:
            source = OAuthClientCredentialsTokenSource(
                OAuthClientCredentials(
                    token_url=f"http://127.0.0.1:{port}/token", client_id="c", client_secret="s"
                )
            )
            assert await source.token() == "tok"
        finally:
            server.close()
        assert paths == ["/token"]

    async def test_session_connects_directly(self):
        server, port, paths = await _start_loopback_server()
        config = McpServerConfig(
            name="platform",
            url=f"http://127.0.0.1:{port}/_mcp",
            protocol="2026-07-28",
            auth=OAuthClientCredentials(
                token_url=f"http://127.0.0.1:{port}/token", client_id="c", client_secret="s"
            ),
        )
        session = McpHttpSession(config)
        try:
            assert await session.call_tool("a", {}) == {"ok": 1}
        finally:
            await session.stop()
            server.close()
        assert paths == ["/token", "/_mcp"]
