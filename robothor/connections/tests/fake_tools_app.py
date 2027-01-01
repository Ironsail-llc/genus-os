"""The fake app with tools: each signed-in person has their own notes.

It speaks MCP over streamable HTTP as a strict server does: a session belongs to
the sign-in that opened it, and nobody else may use it. Who is asking is read
from the access token alone.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest

from robothor.connections.tests.fake_app import FakeApp

if TYPE_CHECKING:
    from http.server import BaseHTTPRequestHandler


def _tool(name: str, *, reads: bool | None = None, **properties: str) -> dict[str, Any]:
    tool: dict[str, Any] = {
        "name": name,
        "description": f"{name} in the app",
        "inputSchema": {
            "type": "object",
            "properties": {key: {"type": kind} for key, kind in properties.items()},
        },
    }
    if reads is not None:
        tool["annotations"] = {"readOnlyHint": reads}
    return tool


class ToolsApp(FakeApp):
    def __init__(self) -> None:
        super().__init__()
        self.notes: dict[str, list[str]] = {}
        self.extra_tools: dict[str, list[dict[str, Any]]] = {}
        #: access token -> who signed in
        self.people: dict[str, str] = {}
        self.sessions: dict[str, str] = {}
        #: (person, tool, arguments) of every call the app carried out.
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        #: (person, method) of everything asked for.
        self.asked: list[tuple[str, str]] = []
        self.dead_tokens: set[str] = set()
        #: Set: a reading call waits here until as many people are in it.
        self.together: threading.Barrier | None = None
        #: What to do instead of answering a change: "hang up", "refuse", "hold"
        #: (until ``may_answer``), or an HTTP status.
        self.trouble: str | int | None = None
        self.as_events = False
        #: A request of the app's own, sent before it answers a change, and the
        #: status it gives the reply.
        self.asks_first: dict[str, Any] | None = None
        self.reply_status = 202
        self.replied = threading.Event()
        #: Cleared: it takes the end of a session, and does not answer that.
        self.may_close = threading.Event()
        self.may_close.set()
        self.closed: list[str] = []
        self.server.RequestHandlerClass.do_DELETE = self._delete  # type: ignore[attr-defined]

    @property
    def _delete(self) -> Any:
        app = self

        def do_delete(h: BaseHTTPRequestHandler) -> None:
            app.closed.append(h.headers.get("Mcp-Session-Id") or "")
            app.may_close.wait(20)
            app._send(h, 200, {})

        return do_delete

    def sign_in(self, sign_in_id: str = "") -> tuple[str, str]:
        access, refresh = super().sign_in(sign_in_id)
        self.people[access] = self.refreshes[refresh]
        return access, refresh

    def tools(self, person: str) -> list[dict[str, Any]]:
        return [
            _tool("list_notes", reads=True),
            _tool("create_note", reads=False, title="string", due="string"),
            _tool("delete_note", title="string"),
            _tool("run_action", action="string", body="object"),
            *self.extra_tools.get(person, []),
        ]

    def _post(self, h: BaseHTTPRequestHandler) -> None:
        if urlsplit(h.path).path != "/mcp":
            return super()._post(h)
        message = json.loads(h.rfile.read(int(h.headers["Content-Length"])))
        token = (h.headers.get("Authorization") or "").removeprefix("Bearer ")
        person = self.people.get(token)
        if person is None or token in self.dead_tokens:
            return self._send(h, 401, {"error": f"no such token {token}"})
        if "method" not in message:
            self.replied.set()
            return self._send(h, self.reply_status, {})
        method = message["method"]
        self.asked.append((person, method))
        if method == "initialize":
            session = uuid.uuid4().hex
            self.sessions[session] = token
            result = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "notes", "version": "1"},
            }
            return self._rpc(h, message, result, session)
        if self.sessions.get(h.headers.get("Mcp-Session-Id") or "") != token:
            return self._send(h, 404, {"error": "no such session"})
        if "id" not in message:
            h.send_response(202)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return None
        if method == "tools/list":
            return self._page(h, message, person)
        return self._call(h, message, person)

    def _page(self, h: BaseHTTPRequestHandler, message: dict[str, Any], person: str) -> None:
        """Two tools a page, as an app with many tools answers."""
        tools = self.tools(person)
        at = int((message.get("params") or {}).get("cursor") or 0)
        result: dict[str, Any] = {"tools": tools[at : at + 2]}
        if at + 2 < len(tools):
            result["nextCursor"] = str(at + 2)
        self._rpc(h, message, result)

    def _call(self, h: BaseHTTPRequestHandler, message: dict[str, Any], person: str) -> None:
        name, given = message["params"]["name"], message["params"].get("arguments") or {}
        changes = name != "list_notes"
        if changes and self.trouble == "refuse":
            return self._rpc(h, message, self._said("The notebook is closed.", failed=True))
        if changes and isinstance(self.trouble, int):
            return self._send(h, self.trouble, {})
        with self.lock:
            self.calls.append((person, name, given))
            if name == "create_note":
                self.notes.setdefault(person, []).append(given["title"])
        if changes and self.trouble == "hang up":
            h.connection.close()
            return None
        if changes and self.trouble == "hold":
            self.may_answer.wait(20)
        if not changes and self.together is not None:
            self.together.wait(20)
        if name == "list_notes":
            return self._rpc(h, message, self._said(json.dumps(self.notes.get(person, []))))
        return self._rpc(h, message, self._said(f"ok: {name}"))

    def _said(self, text: str, *, failed: bool = False) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": text}], "isError": failed}

    def _rpc(
        self,
        h: BaseHTTPRequestHandler,
        message: dict[str, Any],
        result: dict[str, Any],
        session: str = "",
    ) -> None:
        raw = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result})
        kind = "application/json"
        first = self.asks_first if message["method"] == "tools/call" else None
        if self.as_events or first:
            raw, kind = f"event: message\ndata: {raw}\n\n", "text/event-stream"
        try:
            if first:
                h.send_response(200)
                h.send_header("Content-Type", kind)
                h.end_headers()
                h.wfile.write(f"event: message\ndata: {json.dumps(first)}\n\n".encode())
                h.wfile.flush()
                self.replied.wait(5)
                if self.reply_status >= 400:
                    return  # it did what was asked, and says no more
                h.wfile.write(raw.encode())
                return
            h.send_response(200)
            h.send_header("Content-Type", kind)
            if session:
                h.send_header("Mcp-Session-Id", session)
            h.send_header("Content-Length", str(len(raw)))
            h.end_headers()
            h.wfile.write(raw.encode())
        except OSError:
            return


def connect(
    app: ToolsApp, tenant: str, user: str, name: str, *notes: str, label: str | None = None
) -> str:
    """``user`` signed in to the app as ``name``, who has ``notes``. The access token."""
    from robothor.connections import store

    access, refresh = app.sign_in(name)
    app.notes[name] = list(notes)
    store.save(
        store.Owner(tenant, user, "notes"),
        store.Tokens(
            access=access,
            refresh=refresh,
            mcp_url=app.mcp_url,
            resource=app.mcp_url,
            issuer=app.base,
            client_id="genus",
        ),
        label=f"{name}@example.com" if label is None else label,
        scopes=[],
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    return access


@pytest.fixture
def tools_app():
    app = ToolsApp()
    yield app
    app.may_answer.set()
    app.may_close.set()
    app.server.shutdown()
    app.server.server_close()
