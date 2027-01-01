"""The apps an admin offers, and the only addresses a server may call for them.

One row per tenant and app in ``connector_catalog``: the bridge (sign-in) and
each engine (tool calls) read the same rows, and share no files. An admin sets
them with ``genus connector``, which needs a shell on the instance: a
declaration names addresses the server itself will call.

A declaration holds no secret. Genus always uses PKCE; an app that wants a
client secret too has it set apart, sealed, and read only when it is sent.
"""

from __future__ import annotations

import ipaddress
import logging
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import urlsplit

from psycopg2.extras import Json, RealDictCursor
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from robothor.connections.errors import AppSetupProblem, UnknownConnector
from robothor.connections.seal import client_secret_record, seal, unseal
from robothor.connections.store import keyring
from robothor.db import connection
from robothor.views.sources import HUMAN_ROLES

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)

_DEFAULT_PORTS = {"https": 443, "http": 80}


def origin(url: str) -> str | None:
    """``scheme://host:port``, or None for an address no request may go to.

    https only, except to this machine: a token travels in these requests.
    """
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port or _DEFAULT_PORTS.get(parts.scheme)
    except ValueError:
        return None
    if not host or not port or "@" in parts.netloc:
        return None
    if parts.scheme == "http":
        try:
            local = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False
        if not local:
            return None
    elif parts.scheme != "https":
        return None
    return f"{parts.scheme}://{host}:{port}"


def _address(url: str) -> str:
    parts = urlsplit(url)
    if origin(url) is None or parts.query or parts.fragment:
        raise ValueError(
            "must be an https address (http only to this machine) without a user name, "
            "query or fragment"
        )
    return url


Address = Annotated[str, StringConstraints(max_length=500), AfterValidator(_address)]
Scope = Annotated[str, StringConstraints(pattern=r"^[\x21\x23-\x5B\x5D-\x7E]{1,200}$")]


def _role(role: str) -> str:
    if role not in HUMAN_ROLES:
        raise ValueError(f"must be one of {', '.join(sorted(HUMAN_ROLES))}")
    return role


Role = Annotated[str, AfterValidator(_role)]
#: A name, or a pattern with ``*``. Capitals and outer spaces make no difference.
Names = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


def _names(pattern: str, name: str) -> bool:
    return fnmatchcase(name.strip().casefold(), pattern.casefold())


class BlockedAction(BaseModel):
    """For a tool that runs the action named in one of its arguments."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    tool: Names
    argument: str = Field(min_length=1, max_length=200)
    values: list[Names] = Field(min_length=1, max_length=500)

    def blocks(self, tool: str, arguments: Mapping[str, Any]) -> bool:
        if not _names(self.tool, tool):
            return False
        action = arguments.get(self.argument)
        # A call that does not plainly say which action it runs is not let through.
        return not isinstance(action, str) or any(_names(v, action) for v in self.values)


class Connector(BaseModel):
    # A refused declaration may hold a secret someone pasted: never print it.
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    name: str = Field(min_length=1, max_length=80)
    mcp_url: Address
    client_id: str = Field(min_length=1, max_length=500)
    scopes: list[Scope] = Field(default_factory=list, max_length=100)
    #: The sign-in servers (issuers) this app may send people to.
    authorization_servers: list[Address] = Field(min_length=1, max_length=5)
    #: Further addresses those servers use, e.g. a token endpoint on another host.
    other_origins: list[Address] = Field(default_factory=list, max_length=10)
    #: Who may use the app. None: everybody.
    roles: list[Role] | None = Field(default=None, min_length=1)
    #: What nobody may do in it through Genus.
    blocked_tools: list[Names | BlockedAction] = Field(default_factory=list, max_length=200)

    def is_for(self, role: str) -> bool:
        return self.roles is None or role in self.roles

    def blocks(self, tool: str, arguments: Mapping[str, Any] | None = None) -> bool:
        """Whether this call is blocked; without ``arguments``, the whole tool."""
        return any(
            _names(rule, tool)
            if isinstance(rule, str)
            else arguments is not None and rule.blocks(tool, arguments)
            for rule in self.blocked_tools
        )

    def may_call(self, url: str) -> bool:
        wanted = origin(url)
        return wanted is not None and wanted in {
            origin(u) for u in (self.mcp_url, *self.authorization_servers, *self.other_origins)
        }


def offered(tenant_id: str) -> list[Connector]:
    with (
        connection.tenant_scope(tenant_id),
        connection.get_connection() as conn,
        conn.cursor(cursor_factory=RealDictCursor) as cur,
    ):
        cur.execute(
            "SELECT declaration FROM connector_catalog WHERE tenant_id = %s ORDER BY connector",
            (tenant_id,),
        )
        return [Connector.model_validate(row["declaration"]) for row in cur.fetchall()]


def get(tenant_id: str, connector_id: str) -> Connector:
    for connector in offered(tenant_id):
        if connector.id == connector_id:
            return connector
    raise UnknownConnector


def put(tenant_id: str, connector: Connector) -> None:
    """Offer an app, or change one. Its client secret stays only while the client
    and the sign-in servers it was set for do: it must not go anywhere new."""
    with (
        connection.tenant_scope(tenant_id),
        connection.get_connection() as conn,
        conn.cursor() as cur,
    ):
        cur.execute(
            "INSERT INTO connector_catalog AS c (tenant_id, connector, declaration) "
            "VALUES (%s, %s, %s) ON CONFLICT (tenant_id, connector) DO UPDATE SET "
            "sealed_client_secret = CASE "
            "WHEN c.declaration->'client_id' = EXCLUDED.declaration->'client_id' "
            "AND c.declaration->'authorization_servers' "
            "= EXCLUDED.declaration->'authorization_servers' "
            "THEN c.sealed_client_secret END, "
            "declaration = EXCLUDED.declaration, updated_at = now()",
            (tenant_id, connector.id, Json(connector.model_dump())),
        )


def remove(tenant_id: str, connector_id: str) -> bool:
    """Stop offering an app. Nobody's connection to it can be used after this;
    the rows stay until their owners disconnect, or work again if it returns."""
    with (
        connection.tenant_scope(tenant_id),
        connection.get_connection() as conn,
        conn.cursor() as cur,
    ):
        cur.execute(
            "DELETE FROM connector_catalog WHERE tenant_id = %s AND connector = %s",
            (tenant_id, connector_id),
        )
        return bool(cur.rowcount)


def set_client_secret(tenant_id: str, connector_id: str, secret: str | None) -> None:
    """Keep the secret this app gave Genus, sealed; None forgets it. Nobody has to
    sign in again: it is no part of anyone's connection."""
    sealed = None
    if secret is not None:
        sealed = seal(secret, keyring(), tenant_id, None, client_secret_record(connector_id))
    with (
        connection.tenant_scope(tenant_id),
        connection.get_connection() as conn,
        conn.cursor() as cur,
    ):
        cur.execute(
            "UPDATE connector_catalog SET sealed_client_secret = %s, updated_at = now() "
            "WHERE tenant_id = %s AND connector = %s",
            (sealed, tenant_id, connector_id),
        )
        if cur.rowcount != 1:
            raise UnknownConnector


def confidential(tenant_id: str) -> set[str]:
    """The ids of the apps that have a client secret. Does not read the secrets."""
    with (
        connection.tenant_scope(tenant_id),
        connection.get_connection() as conn,
        conn.cursor() as cur,
    ):
        cur.execute(
            "SELECT connector FROM connector_catalog "
            "WHERE tenant_id = %s AND sealed_client_secret IS NOT NULL",
            (tenant_id,),
        )
        return {connector_id for (connector_id,) in cur.fetchall()}


def client_secret(tenant_id: str, connector_id: str) -> str | None:
    """The secret to send, or None when none is set."""
    with (
        connection.tenant_scope(tenant_id),
        connection.get_connection() as conn,
        conn.cursor() as cur,
    ):
        cur.execute(
            "SELECT sealed_client_secret FROM connector_catalog "
            "WHERE tenant_id = %s AND connector = %s",
            (tenant_id, connector_id),
        )
        found = cur.fetchone()
    if not found or found[0] is None:
        return None
    secret = unseal(
        bytes(found[0]), keyring()[1], tenant_id, None, client_secret_record(connector_id)
    )
    if secret is None:
        logger.error("connections: the client secret of %s does not open", connector_id)
        raise AppSetupProblem
    return secret
