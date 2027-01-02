"""One way for a bridge route to call the engine.

The split is decided in the design: real work stays in the engine behind
``/api/admin/*`` and the ``engine:control`` scope, and the bridge proxies. That
only holds if the proxying itself is one function — a second hand-rolled
``httpx`` call with its own token, timeout and error handling is how two halves
of the same appliance end up disagreeing about what an error looks like.

The credential is minted per call and lives seconds. It is a *service* token in
the engine's own audience: ``verify_engine_token`` refuses a bridge-audience
service token outright, so this is not a case of the bridge lending an agent
credential more authority than it had.

Where the engine IS, and how the token is minted, moved to
``robothor.engine_control`` when the CLI and the doctor came to need the same
two answers. This module keeps what is specific to PROXYING: the path check
(these paths are assembled from ids a caller supplied) and the async client.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sys
from typing import TYPE_CHECKING, Any

import httpx
from starlette.responses import JSONResponse, Response, StreamingResponse

from robothor.engine_control import TOKEN_TTL_SECONDS as TOKEN_TTL_SECONDS
from robothor.engine_control import control_token
from robothor.engine_control import engine_base_url as _shared_base_url
from robothor.sanitize import sanitize_log
from routers import _operator

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

logger = logging.getLogger(__name__)

#: The service identity the engine's audit trail sees for these calls.
SERVICE_ID = "genus-bridge"

DEFAULT_TIMEOUT_SECONDS = 30.0

#: Methods the engine treats as safe to repeat. A pooled connection the engine
#: closed while it sat idle fails the next request with ``RemoteProtocolError``,
#: and that request is retried once on a fresh connection -- but only for
#: these: a POST may already have been acted on before the connection dropped.
_IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})


def _worth_one_retry(method: str, error: httpx.HTTPError) -> bool:
    """A refused connect sent nothing; a dropped idle connection is safe to
    replay only for an idempotent method."""
    if isinstance(error, httpx.ConnectError):
        return True
    return isinstance(error, httpx.RemoteProtocolError) and method.upper() in _IDEMPOTENT_METHODS


#: The shape every engine path must have. The sibling of the scheme check in
#: ``robothor.engine_control.engine_base_url``, and newly load-bearing: paths used to be literals in this repo, and now the
#: agent-manifest routes assemble one from an agent id a caller supplied. A
#: path beginning ``//host`` or carrying a scheme, a query or a fragment would
#: move the request to a different server, or past the engine's own
#: ``/api/admin`` scope gate — neither of which is a thing a proxy should be
#: able to be talked into. One check at the sink, so no caller has to remember.
_SAFE_ENGINE_PATH = re.compile(
    r"/(?:api/[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*/?|a2a/v1/[A-Za-z0-9._~:-]+(?:/[A-Za-z0-9._~:-]+)*"
    r"|chat/assistant/[0-9a-f-]{36}/(?:messages(?:/[0-9]+/retry)?|stream|stop|changes/[0-9a-f-]{36}))"
)


def _checked_path(path: str) -> str:
    """Return *path* if it is a literal engine API or A2A path, else refuse.

    ``.`` and ``..`` are rejected as whole segments and not left to the regex:
    they are spelled out of characters the regex allows, and httpx NORMALISES
    them before it dials — ``/api/admin/../../etc/passwd`` reaches the engine
    as ``/etc/passwd``, which is outside every path ``engine/auth.py`` scopes.

    Raises rather than answering the browser: every path here is constructed by
    this repo's own code, so a value that fails this is a programming error,
    and the same judgement ``engine_base_url`` already makes about a bad scheme.
    """
    if not _SAFE_ENGINE_PATH.fullmatch(path) or any(
        segment in {".", ".."} for segment in path.split("/")
    ):
        raise ValueError("engine path must be a literal /api/..., /a2a/v1/... or private chat path")
    return path


def _target(tenant: str | None) -> str:
    """The tenant whose engine a call is for. ``None`` is the platform tenant."""
    return tenant or _operator.PLATFORM_TENANT


def engine_base_url(tenant: str | None = None) -> str:
    """Where *tenant*'s engine answers. Loopback unless deployment says otherwise.

    Shared with ``robothor.engine_control``, which the CLI and the doctor use:
    two answers to "where is the engine" is how a control call reaches a
    different instance than the one the operator is reading about. The
    platform tenant is decided HERE, by the same constant the gates use, so a
    root request always reaches the root engine.
    """
    target = _target(tenant)
    return _shared_base_url(None if target == _operator.PLATFORM_TENANT else target)


def _shared_client() -> httpx.AsyncClient | None:
    """The lifespan's client, when the bridge app is running.

    Read from ``sys.modules`` rather than imported: importing ``bridge_service``
    from a router would assemble the whole app as a side effect, and a script
    or a test that uses this module without the app has no lifespan client to
    share. ``bridge_service`` registers itself under that name even when run as
    ``__main__``, so this finds the instance the lifespan populated.

    A closed client counts as none: one that outlived its lifespan would
    raise ``RuntimeError`` rather than an ``httpx`` error, and the route would
    answer a 500 instead of the 502 a dead engine gets. So does a caller on a
    different event loop than the one the client was opened on (a ``def``
    route driving this with ``asyncio.run`` in a worker thread): an httpx
    client's pooled connections belong to one loop, and that caller gets a
    one-off client instead.
    """
    service = sys.modules.get("bridge_service")
    client: httpx.AsyncClient | None = getattr(service, "http_client", None)
    if client is None or client.is_closed:
        return None
    if getattr(service, "http_client_loop", None) is not asyncio.get_running_loop():
        return None
    return client


async def _send_pooled(
    client: httpx.AsyncClient, method: str, url: str, **kwargs: Any
) -> httpx.Response:
    """One request on the shared pool, retried once where that is safe."""
    try:
        return await client.request(method, url, **kwargs)
    except httpx.HTTPError as error:
        if not _worth_one_retry(method, error):
            raise
    return await client.request(method, url, **kwargs)


def _engine_token(
    tenant: str | None = None,
    *,
    scopes: tuple[str, ...] | None = None,
) -> str:
    # ``require_existing_key=False``: the guard is for a CLI or a doctor on a
    # box whose vault may be unreadable, where minting would generate and
    # upsert a signing key. A bridge process that could not resolve the key
    # could not have verified the session of the caller it is proxying for, so
    # the check is pure latency here -- a live vault read per proxied request.
    #
    # Minted for the tenant being CALLED: each tenant's engine refuses a token
    # for any tenant but its own (``engine/auth.py``).
    if scopes is None:
        return control_token(SERVICE_ID, _target(tenant), require_existing_key=False)
    from robothor.auth.tokens import issue_service_token
    from robothor.engine.auth import ENGINE_AUDIENCE

    return issue_service_token(
        SERVICE_ID,
        _target(tenant),
        audience=ENGINE_AUDIENCE,
        scopes=scopes,
        ttl_seconds=TOKEN_TTL_SECONDS,
    )


#: Longer than the engine's keepalive (15 s), so silence past it is a dead engine.
STREAM_READ_TIMEOUT_SECONDS = 60.0


def _unreachable() -> JSONResponse:
    message = "The assistant cannot be reached. Try again."
    detail = {"error": "engine_unavailable", "message": message, "field": None}
    return JSONResponse({"detail": detail}, status_code=502)


async def engine_passthrough(
    method: str,
    path: str,
    *,
    authorization: str,
    tenant: str | None = None,
    json: dict[str, Any] | None = None,
) -> Response:
    """Send the PERSON's own request on, and stream the answer back as it comes.

    The only call here that does not mint a token: the engine has to decide as
    the person asking, and the bridge's own credential would say it is a
    service. A browser that leaves closes this connection, not the answer.
    Nothing of the body is logged.
    """
    url = f"{engine_base_url(tenant)}{_checked_path(path)}"
    timeout = httpx.Timeout(DEFAULT_TIMEOUT_SECONDS, read=STREAM_READ_TIMEOUT_SECONDS)
    shared = _shared_client()
    client = shared if shared is not None else httpx.AsyncClient()

    async def close(response: httpx.Response | None = None) -> None:
        if response is not None:
            await response.aclose()
        if client is not shared:
            await client.aclose()

    request = client.build_request(
        method, url, json=json, headers={"Authorization": authorization}, timeout=timeout
    )
    try:
        upstream = await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        await close()
        logger.warning("Engine call %s failed: %s", method, type(exc).__name__)
        return _unreachable()

    kind = upstream.headers.get("content-type", "application/json")
    if not kind.startswith("text/event-stream"):  # a refusal, or a short answer
        try:
            content = await upstream.aread()
        except httpx.HTTPError as exc:
            logger.warning("Engine call %s failed: %s", method, type(exc).__name__)
            return _unreachable()
        finally:
            await close(upstream)
        return Response(content, status_code=upstream.status_code, media_type=kind)

    async def body() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        except httpx.HTTPError as exc:
            # The headers are out. The browser picks the answer up again.
            logger.warning("Engine stream ended early: %s", type(exc).__name__)
        finally:
            await close(upstream)

    return StreamingResponse(body(), status_code=upstream.status_code, media_type=kind)


async def engine_request(
    method: str,
    path: str,
    *,
    json: dict[str, Any] | None = None,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    extra_headers: dict[str, str] | None = None,
    scopes: tuple[str, ...] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    tenant: str | None = None,
) -> tuple[int, Any]:
    """Call one route on *tenant*'s engine, returning ``(status_code, decoded body)``.

    Every route passes ``get_tenant_id(request)`` — the ACTING tenant — so a
    root admin who switched into a child reaches the child's engine. ``None``
    is the platform tenant, for callers with no request (the first-run wizard).

    Never logs ``json``: the only bodies that travel this way carry a
    credential the operator has just typed, and a debug line is a permanent
    place for it. Failures are reported as a status and a fixed message rather
    than by re-raising, so a proxying route answers the browser with something
    actionable instead of a 500 and a traceback.
    """
    url = f"{engine_base_url(tenant)}{_checked_path(path)}"
    req_headers: dict[str, str] = {}
    for mapping in (headers, extra_headers):
        if mapping:
            for k, v in mapping.items():
                if k.lower() != "authorization" and v is not None:
                    req_headers[k] = str(v)
    token = _engine_token(tenant) if scopes is None else _engine_token(tenant, scopes=scopes)
    req_headers["Authorization"] = f"Bearer {token}"
    req_kwargs: dict[str, Any] = {"json": json, "headers": req_headers}
    if params:
        req_kwargs["params"] = params
    shared = _shared_client()
    try:
        if shared is not None:
            # One pool for every engine call: a new client per call was a new
            # connection (and handshake) per proxied request.
            response = await _send_pooled(shared, method, url, timeout=timeout, **req_kwargs)
        else:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.request(method, url, **req_kwargs)
    except httpx.HTTPError as exc:
        # ``path`` is sanitized because it is no longer always a literal: the
        # agent-manifest routes build one from an id the caller supplied, and a
        # newline in a log argument forges records.
        logger.warning(
            "Engine call %s %s failed: %s", method, sanitize_log(path), type(exc).__name__
        )
        return 502, {"error": "engine unavailable"}

    try:
        body = response.json()
    except ValueError:
        body = {"error": "engine returned a non-JSON response"}
    return response.status_code, body
