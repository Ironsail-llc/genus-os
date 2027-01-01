"""The requests to an app's sign-in server, and to nowhere else.

Discovery models and address rules are the MCP SDK's (``mcp.client.auth``).
Its ``OAuthClientProvider`` is not used: it runs the whole sign-in inside one
process and guards a refresh with an in-process lock, while here a sign-in spans
two web requests and a refresh is shared by several processes.

Nothing raised or logged here carries a token, a code, a client secret, or text the other server
wrote: servers echo rejected credentials in ``error_description``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import httpx
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    extract_field_from_www_auth,
    issuers_match,
)
from mcp.shared.auth import OAuthMetadata, OAuthToken, ProtectedResourceMetadata
from mcp.shared.auth_utils import check_resource_allowed
from pydantic import ValidationError

from robothor.connections.errors import AppSetupProblem, TemporarilyUnavailable

if TYPE_CHECKING:
    from robothor.connections.catalog import Connector
    from robothor.connections.store import Tokens

logger = logging.getLogger(__name__)

#: The longest one request may take, answer included.
REQUEST_SECONDS = 8.0
MAX_ANSWER_BYTES = 256 * 1024
#: Longer lifetimes than this are read as this.
MAX_LIFETIME_SECONDS = 365 * 24 * 3600

# Some servers say with these answers that a sign-in has ended. Genus cannot tell, so
# it keeps the tokens and tells the person both ways out.
SETUP_OR_SIGN_IN = (
    "This app is not set up correctly here. Ask your administrator, or sign in to it again."
)
WAIT_OR_SIGN_IN = (
    "That app's sign-in service did not answer as expected. "
    "Try again in a minute, or sign in to it again."
)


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
    #: How a client may prove itself at each, as far as the server says.
    token_auth: list[str] | None
    revocation_auth: list[str] | None
    s256: bool
    #: It promises to name itself in the answer the browser brings back.
    names_itself: bool


@dataclass(frozen=True)
class Grant:
    access: str = field(repr=False)
    refresh: str | None = field(repr=False)
    expires_in: int | None
    scopes: list[str] | None
    #: The account's name at the other app, to show its owner. Not verified.
    label: str = ""


def _client(url: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=REQUEST_SECONDS,
        follow_redirects=False,
        # Through a proxy only when the proxy sees a tunnel, not the token.
        trust_env=urlsplit(url).scheme == "https",
    )


async def _call(
    connector: Connector,
    method: str,
    url: str,
    form: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[httpx.Response, Any]:
    """One request to a declared address: the answer and its JSON body (or None)."""
    if not connector.may_call(url):
        logger.warning("connections: %s names an address that is not declared", connector.id)
        raise TemporarilyUnavailable
    body = b""
    answer: httpx.Response | None = None
    problem: TemporarilyUnavailable | None = None
    try:
        async with (
            asyncio.timeout(REQUEST_SECONDS),
            _client(url) as client,
            client.stream(
                method, url, data=form, headers={"Accept": "application/json", **(headers or {})}
            ) as response,
        ):
            answer = response
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_ANSWER_BYTES:
                    problem = NoAnswer()
                    break
    except (httpx.ConnectError, httpx.ConnectTimeout):
        problem = TemporarilyUnavailable()
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError):
        problem = NoAnswer()
    if problem is not None or answer is None:
        # Raised out here so the request, and the token in it, is not chained on.
        logger.warning("connections: %s did not answer at its sign-in address", connector.id)
        raise problem or NoAnswer()
    try:
        return answer, json.loads(body)
    except ValueError:
        return answer, None


async def resource(connector: Connector) -> tuple[str, str]:
    """What the app calls itself, and which declared sign-in server it uses."""
    urls = build_protected_resource_metadata_discovery_urls(None, connector.mcp_url)
    for url in urls:
        found = await _resource_at(connector, url)
        if found:
            return found
    # An app may say where its description is only when it refuses a request.
    refused, _ = await _call(connector, "GET", connector.mcp_url)
    named = extract_field_from_www_auth(refused, "resource_metadata")
    found = await _resource_at(connector, named) if named else None
    if found:
        return found
    logger.warning("connections: %s does not say how to sign in to it", connector.id)
    raise TemporarilyUnavailable


async def _resource_at(connector: Connector, url: str) -> tuple[str, str] | None:
    answer, said = await _call(connector, "GET", url)
    if answer.status_code != 200 or not isinstance(said, dict):
        return None
    try:
        ProtectedResourceMetadata.model_validate(said)
    except ValidationError:
        return None
    name = said["resource"]
    if check_resource_allowed(connector.mcp_url, name):
        for declared in connector.authorization_servers:
            if any(issuers_match(declared, listed) for listed in said["authorization_servers"]):
                return name, declared
    logger.warning("connections: %s describes itself differently from its entry", connector.id)
    raise TemporarilyUnavailable


async def server(connector: Connector, issuer: str) -> Server:
    """The sign-in server ``issuer``, which must be one the catalogue declares."""
    if not any(issuers_match(issuer, declared) for declared in connector.authorization_servers):
        raise TemporarilyUnavailable
    for url in build_oauth_authorization_server_metadata_discovery_urls(issuer, connector.mcp_url):
        answer, said = await _call(connector, "GET", url)
        if answer.status_code != 200 or not isinstance(said, dict):
            continue
        try:
            OAuthMetadata.model_validate(said)
        except ValidationError:
            continue
        revoke = said.get("revocation_endpoint")
        token_auth = said.get("token_endpoint_auth_methods_supported")
        found = Server(
            issuer=said["issuer"],
            authorization_endpoint=said["authorization_endpoint"],
            token_endpoint=said["token_endpoint"],
            revocation_endpoint=revoke if revoke and connector.may_call(revoke) else None,
            token_auth=token_auth,
            # Few servers list this apart; then they take what they take for tokens.
            revocation_auth=said.get("revocation_endpoint_auth_methods_supported") or token_auth,
            s256="S256" in (said.get("code_challenge_methods_supported") or []),
            names_itself=said.get("authorization_response_iss_parameter_supported") is True,
        )
        if not issuers_match(found.issuer, issuer):
            logger.warning("connections: %s's sign-in server gives another name", connector.id)
            raise TemporarilyUnavailable
        return found
    logger.warning("connections: %s's sign-in server does not describe itself", connector.id)
    raise TemporarilyUnavailable


def client_proof(
    connector: Connector, secret: str | None, methods: list[str] | None
) -> tuple[dict[str, str], dict[str, str]]:
    """The form fields and headers that say who is asking. One way only, as the
    server lists it: by header when it lists both or says nothing."""
    if secret is None:
        return {"client_id": connector.client_id}, {}
    if not methods or "client_secret_basic" in methods:
        pair = f"{quote(connector.client_id, safe='')}:{quote(secret, safe='')}"
        return {}, {"Authorization": f"Basic {base64.b64encode(pair.encode()).decode()}"}
    if "client_secret_post" in methods:
        return {"client_id": connector.client_id, "client_secret": secret}, {}
    logger.error("connections: %s's sign-in server takes no client secret", connector.id)
    raise AppSetupProblem


async def _token_request(
    connector: Connector, where: Server, secret: str | None, form: dict[str, str]
) -> Grant:
    who, headers = client_proof(connector, secret, where.token_auth)
    answer, said = await _call(connector, "POST", where.token_endpoint, {**form, **who}, headers)
    status = answer.status_code
    if 400 <= status < 500:
        error = said.get("error") if isinstance(said, dict) else None
        if error == "invalid_grant":
            raise GrantRefused
        if status == 401 or error in ("invalid_client", "unauthorized_client"):
            # Genus was refused before anyone's code or refresh token was looked at.
            logger.error(
                "connections: %s's sign-in server refused the client id or secret (HTTP %d); "
                "set it with 'genus connector secret %s'",
                connector.id,
                status,
                connector.id,
            )
            if error == "unauthorized_client":
                raise AppSetupProblem(SETUP_OR_SIGN_IN)
            raise AppSetupProblem
        logger.warning(
            "connections: %s's sign-in server refused a request (HTTP %d)", connector.id, status
        )
        raise TemporarilyUnavailable(WAIT_OR_SIGN_IN)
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
        raise NoAnswer(WAIT_OR_SIGN_IN if isinstance(said, dict) and "error" in said else None)
    lifetime = token.expires_in
    return Grant(
        access=token.access_token,
        refresh=token.refresh_token or None,
        expires_in=None if lifetime is None else max(0, min(lifetime, MAX_LIFETIME_SECONDS)),
        scopes=token.scope.split() if token.scope else None,
        label=_label(said.get("id_token")),
    )


def _label(id_token: Any) -> str:
    """The name in an identity token. It came straight from the sign-in server and
    is only shown to its owner, so its signature is not checked."""
    try:
        part = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        names = [claims.get(k) for k in ("email", "preferred_username", "name")]
    except (AttributeError, IndexError, ValueError):
        return ""
    label = next((n for n in names if isinstance(n, str) and n.strip()), "")
    return "".join(ch for ch in label if ch.isprintable()).strip()[:200]


def authorization_url(where: Server, **params: str) -> str:
    """Where to send the person's browser."""
    parts = urlsplit(where.authorization_endpoint)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in params]
    return urlunsplit(parts._replace(query=urlencode([*query, *params.items()]), fragment=""))


async def exchange(
    connector: Connector,
    issuer: str,
    secret: str | None,
    *,
    code: str,
    verifier: str,
    redirect: str,
    resource: str,
) -> Grant:
    """Trade the code the browser brought back for tokens."""
    where = await server(connector, issuer)
    return await _token_request(
        connector,
        where,
        secret,
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect,
            "resource": resource,
        },
    )


async def revoke(connector: Connector, held: Tokens, secret: str | None) -> bool:
    """Ask the app to end these tokens. False when it has no way to, or did not."""
    try:
        where = await server(connector, held.issuer)
        if where.revocation_endpoint is None:
            return False
        who, headers = client_proof(connector, secret, where.revocation_auth)
        ended = True
        for token, kind in ((held.refresh, "refresh_token"), (held.access, "access_token")):
            if token:
                answer, _ = await _call(
                    connector,
                    "POST",
                    where.revocation_endpoint,
                    {"token": token, "token_type_hint": kind, **who},
                    headers,
                )
                ended = ended and answer.status_code == 200
        return ended
    except (AppSetupProblem, TemporarilyUnavailable):
        return False


async def refresh(connector: Connector, held: Tokens, secret: str | None = None) -> Grant:
    """Trade a refresh token for a new pair. The old one may be spent after this.

    :class:`NoAnswer` means it may have been spent and nobody knows; any other
    :class:`TemporarilyUnavailable`, and :class:`AppSetupProblem`, mean it was not.
    """
    where = await _before_sending(server(connector, held.issuer))
    return await _token_request(
        connector,
        where,
        secret,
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
