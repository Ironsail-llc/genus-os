"""The requests to an app's sign-in server, and to nowhere else.

Discovery models and address rules are the MCP SDK's (``mcp.client.auth``).
Its ``OAuthClientProvider`` is not used: it runs the whole sign-in inside one
process and guards a refresh with an in-process lock, while here a sign-in spans
two web requests and a refresh is shared by several processes.

Nothing raised or logged here carries a token, a code, or text the other server
wrote: servers echo rejected credentials in ``error_description``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    issuers_match,
)
from mcp.shared.auth import OAuthMetadata, OAuthToken
from pydantic import ValidationError

from robothor.connections.errors import TemporarilyUnavailable

if TYPE_CHECKING:
    from robothor.connections.catalog import Connector
    from robothor.connections.store import Tokens

logger = logging.getLogger(__name__)

#: The longest one request may take, answer included.
REQUEST_SECONDS = 10.0
MAX_ANSWER_BYTES = 256 * 1024
#: Longer lifetimes than this are read as this.
MAX_LIFETIME_SECONDS = 365 * 24 * 3600


class NoAnswer(TemporarilyUnavailable):
    """The request may have been acted on, and the answer is not usable."""


class GrantRefused(Exception):  # noqa: N818 - says what is so
    """``invalid_grant``: this code or refresh token is no good any more."""


@dataclass(frozen=True)
class Server:
    """What a sign-in server says about itself, checked against the catalogue."""

    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    revocation_endpoint: str | None
    s256: bool
    #: It promises to name itself in the answer the browser brings back.
    names_itself: bool


@dataclass(frozen=True)
class Grant:
    access: str = field(repr=False)
    refresh: str | None = field(repr=False)
    expires_in: int | None
    scopes: list[str] | None


def _client(url: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=REQUEST_SECONDS,
        follow_redirects=False,
        # Through a proxy only when the proxy sees a tunnel, not the token.
        trust_env=urlsplit(url).scheme == "https",
    )


async def _call(
    connector: Connector, method: str, url: str, form: dict[str, str] | None = None
) -> tuple[int, Any]:
    """One request to a declared address: its status and JSON body (or None)."""
    if not connector.may_call(url):
        logger.warning("connections: %s names an address that is not declared", connector.id)
        raise TemporarilyUnavailable
    body = b""
    status = 0
    problem: TemporarilyUnavailable | None = None
    try:
        async with (
            asyncio.timeout(REQUEST_SECONDS),
            _client(url) as client,
            client.stream(
                method, url, data=form, headers={"Accept": "application/json"}
            ) as response,
        ):
            status = response.status_code
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_ANSWER_BYTES:
                    problem = NoAnswer()
                    break
    except (httpx.ConnectError, httpx.ConnectTimeout):
        problem = TemporarilyUnavailable()
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError):
        problem = NoAnswer()
    if problem is not None:
        # Raised out here so the request, and the token in it, is not chained on.
        logger.warning("connections: %s did not answer at its sign-in address", connector.id)
        raise problem
    try:
        return status, json.loads(body)
    except ValueError:
        return status, None


async def server(connector: Connector, issuer: str) -> Server:
    """The sign-in server ``issuer``, which must be one the catalogue declares."""
    if not any(issuers_match(issuer, declared) for declared in connector.authorization_servers):
        raise TemporarilyUnavailable
    for url in build_oauth_authorization_server_metadata_discovery_urls(issuer, connector.mcp_url):
        status, said = await _call(connector, "GET", url)
        if status != 200 or not isinstance(said, dict):
            continue
        try:
            OAuthMetadata.model_validate(said)
        except ValidationError:
            continue
        revoke = said.get("revocation_endpoint")
        found = Server(
            issuer=said["issuer"],
            authorization_endpoint=said["authorization_endpoint"],
            token_endpoint=said["token_endpoint"],
            revocation_endpoint=revoke if revoke and connector.may_call(revoke) else None,
            s256="S256" in (said.get("code_challenge_methods_supported") or []),
            names_itself=said.get("authorization_response_iss_parameter_supported") is True,
        )
        if not issuers_match(found.issuer, issuer):
            logger.warning("connections: %s's sign-in server gives another name", connector.id)
            raise TemporarilyUnavailable
        return found
    logger.warning("connections: %s's sign-in server does not describe itself", connector.id)
    raise TemporarilyUnavailable


async def _token_request(connector: Connector, url: str, form: dict[str, str]) -> Grant:
    status, said = await _call(connector, "POST", url, {**form, "client_id": connector.client_id})
    if 400 <= status < 500:
        if isinstance(said, dict) and said.get("error") == "invalid_grant":
            raise GrantRefused
        logger.warning(
            "connections: %s's sign-in server refused a request (HTTP %d)", connector.id, status
        )
        raise TemporarilyUnavailable
    token = None
    if status == 200:
        try:
            token = OAuthToken.model_validate(said)
        except ValidationError:
            token = None
    if token is None or not token.access_token:
        logger.warning(
            "connections: %s's sign-in server gave no token (HTTP %d)", connector.id, status
        )
        raise NoAnswer
    lifetime = token.expires_in
    return Grant(
        access=token.access_token,
        refresh=token.refresh_token or None,
        expires_in=None if lifetime is None else max(0, min(lifetime, MAX_LIFETIME_SECONDS)),
        scopes=token.scope.split() if token.scope else None,
    )


async def refresh(connector: Connector, held: Tokens) -> Grant:
    """Trade a refresh token for a new pair. The old one may be spent after this.

    :class:`NoAnswer` means it may have been spent and nobody knows; any other
    :class:`TemporarilyUnavailable` means it was not.
    """
    where = await _before_sending(server(connector, held.issuer))
    return await _token_request(
        connector,
        where.token_endpoint,
        {
            "grant_type": "refresh_token",
            "refresh_token": held.refresh or "",
            "resource": held.resource,
        },
    )


async def _before_sending(lookup: Any) -> Server:
    try:
        found: Server = await lookup
        return found
    except NoAnswer:
        pass
    raise TemporarilyUnavailable
