"""Another app, on this machine: an MCP address and the sign-in server for it.

It behaves like a strict one. A code works once, for the client, redirect
address, resource and PKCE verifier it was given for. Every refresh replaces the
refresh token, and using a spent one ends the whole sign-in, with no grace.
With ``client_secret`` set it also wants that secret, sent one way only.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, unquote_plus, urlsplit

import pytest


class FakeApp:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.codes: dict[str, dict[str, str]] = {}
        self.refreshes: dict[str, str] = {}  # live refresh token -> sign-in id
        self.ended: set[str] = set()
        self.revoked: list[str] = []
        self.secrets: list[str] = []
        self.expires_in: int | None = 3600
        self.give_refresh = True
        #: Set: every token and revocation request must prove it knows this.
        self.client_secret: str | None = None
        #: (path, how the client proved itself) for each such request.
        self.proofs: list[tuple[str, str]] = []
        self.extra_token_fields: dict[str, Any] = {}
        #: Changes to what the discovery documents say.
        self.metadata: dict[str, Any] = {}
        self.resource_metadata: dict[str, Any] = {}
        #: Where that document is. The MCP address names it when it refuses.
        self.resource_path = "/.well-known/oauth-protected-resource/mcp"
        #: (status, body) to answer /token with instead of working.
        self.token_answer: tuple[int, Any] | None = None
        #: Where a redirect from /token points. Never taken from a request.
        self.redirect_to = ""
        #: Cleared: /token does its work, then holds its answer until set.
        self.may_answer = threading.Event()
        self.may_answer.set()
        self.token_arrived = threading.Event()

        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: Any) -> None:
                return

            def do_GET(self) -> None:
                app._get(self)

            def do_POST(self) -> None:
                app._post(self)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def mcp_url(self) -> str:
        return f"{self.base}/mcp"

    def declaration(self, **change: Any) -> dict[str, Any]:
        return {
            "id": "notes",
            "name": "Notes",
            "mcp_url": self.mcp_url,
            "client_id": "genus",
            "scopes": ["notes.read", "notes.write"],
            "authorization_servers": [self.base],
            **change,
        }

    def token_requests(self, grant: str) -> list[dict[str, str]]:
        return [f for _, path, f in self.requests if path == "/token" and f["grant_type"] == grant]

    def secret(self, kind: str) -> str:
        value = f"{kind}-{uuid.uuid4().hex}"
        self.secrets.append(value)
        return value

    def sign_in(self, sign_in_id: str = "") -> tuple[str, str]:
        """A live access and refresh token, as if someone had signed in."""
        refresh = self.secret("refresh")
        self.refreshes[refresh] = sign_in_id or uuid.uuid4().hex
        return self.secret("access"), refresh

    def approve(self, authorization_url: str) -> dict[str, str]:
        """The person says yes. Returns the query the browser brings back."""
        asked = {k: v[0] for k, v in parse_qs(urlsplit(authorization_url).query).items()}
        assert asked["response_type"] == "code"
        assert asked["code_challenge_method"] == "S256"
        code = self.secret("code")
        self.codes[code] = asked
        return {"code": code, "state": asked["state"], "iss": self.base}

    # ─── what it answers ─────────────────────────────────────────────────

    def _get(self, h: BaseHTTPRequestHandler) -> None:
        path = urlsplit(h.path).path
        self.requests.append(("GET", path, {}))
        if path == self.resource_path:
            return self._send(
                h,
                200,
                {
                    "resource": self.mcp_url,
                    "authorization_servers": [self.base],
                    **self.resource_metadata,
                },
            )
        if path == "/.well-known/oauth-authorization-server":
            return self._send(
                h,
                200,
                {
                    "issuer": self.base,
                    "authorization_endpoint": f"{self.base}/authorize",
                    "token_endpoint": f"{self.base}/token",
                    "revocation_endpoint": f"{self.base}/revoke",
                    "response_types_supported": ["code"],
                    "code_challenge_methods_supported": ["S256"],
                    **self.metadata,
                },
            )
        return self._send(h, 401 if path == "/mcp" else 404, {})

    def _post(self, h: BaseHTTPRequestHandler) -> None:
        raw = h.rfile.read(int(h.headers.get("Content-Length") or 0)).decode()
        form = {k: v[0] for k, v in parse_qs(raw).items()}
        path = urlsplit(h.path).path
        self.requests.append(("POST", path, form))
        if path in ("/token", "/revoke") and not self._knows_the_client(h, path, form):
            # Echoes what it was sent, as some servers do.
            return self._send(h, 401, {"error": "invalid_client", "error_description": raw})
        if path == "/revoke":
            self.revoked.append(form["token"])
            return self._send(h, 200, {})
        if path != "/token":
            return self._send(h, 404, {})
        with self.lock:
            status, body = self.token_answer or self._grant(form)
        self.token_arrived.set()
        self.may_answer.wait(20)
        return self._send(h, status, body)

    def _knows_the_client(self, h: BaseHTTPRequestHandler, path: str, form: dict[str, str]) -> bool:
        header, posted = h.headers.get("Authorization"), form.get("client_secret")
        given, how = posted, "client_secret_post" if posted else "none"
        if header:
            pair = base64.b64decode(header.removeprefix("Basic ")).decode()
            name, given = (unquote_plus(part) for part in pair.split(":", 1))
            how = "client_secret_basic" if posted is None else "both"
            form.setdefault("client_id", name)
        self.proofs.append((path, how))
        methods = self.metadata.get("token_endpoint_auth_methods_supported")
        allowed = methods or ["client_secret_basic", "client_secret_post", "none"]
        return how in allowed and given == self.client_secret

    def _grant(self, form: dict[str, str]) -> tuple[int, Any]:
        refused = (400, {"error": "invalid_grant", "error_description": str(form)})
        if form.get("client_id") != "genus" or form.get("resource") != self.mcp_url:
            return 400, {"error": "invalid_request"}
        if form["grant_type"] == "authorization_code":
            asked = self.codes.pop(form["code"], None)
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
            if (
                asked is None
                or asked["code_challenge"] != challenge
                or asked["redirect_uri"] != form["redirect_uri"]
            ):
                return refused
            sign_in_id = uuid.uuid4().hex
        else:
            spent = form["refresh_token"]
            sign_in_id = self.refreshes.pop(spent, "")
            if not sign_in_id or sign_in_id in self.ended:
                self.ended.update(self.refreshes.values())
                return refused
        access, refresh = self.sign_in(sign_in_id)
        body = {"access_token": access, "token_type": "bearer", **self.extra_token_fields}
        if self.expires_in is not None:
            body["expires_in"] = self.expires_in
        if self.give_refresh:
            body["refresh_token"] = refresh
        return 200, body

    def _send(self, h: BaseHTTPRequestHandler, status: int, body: Any) -> None:
        raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        try:
            h.send_response(status)
            h.send_header("Content-Type", "application/json")
            if status in (301, 302, 307):
                h.send_header("Location", quote(self.redirect_to, safe=":/"))
            if status == 401:
                h.send_header(
                    "WWW-Authenticate",
                    f'Bearer resource_metadata="{self.base}{self.resource_path}"',
                )
            h.send_header("Content-Length", str(len(raw)))
            h.end_headers()
            h.wfile.write(raw)
        except OSError:
            return


@pytest.fixture
def fake_app():
    app = FakeApp()
    yield app
    app.may_answer.set()
    app.server.shutdown()
    app.server.server_close()
