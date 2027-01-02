"""A person's connections, as the rest of Genus uses them.

``usable_token`` is the one way to a token. It is for exactly the person named,
checks their account and the catalogue every time, and when there is no working
connection it raises: there is no shared account to fall back to. Call it for
each use and do not keep the answer, or disabling an account and disconnecting
stop working at once.

**One renewal at a time.** The other app replaces the refresh token on every use
and a second use of the old one ends the sign-in. So a renewal is claimed in the
row first, and every other caller, in any process, waits for its result.

**If the process dies** after the app answered and before the new pair is saved,
that pair is gone. The claim lapses after ``store.RENEWAL_SECONDS``; the next
caller then tries the stored refresh token once. If the app never got the first
request it works. If it did, the app refuses, the tokens are dropped and the
person is asked to sign in again. The same happens when the app's answer was
lost on the way.

**A wrong or expired client secret** is the admin's to fix. The app refuses Genus
before it looks at anyone's refresh token, so everyone keeps theirs, and
connections work again as soon as the secret is right.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from mcp.client.auth import PKCEParameters
from mcp.client.auth.utils import issuers_match

from robothor.connections import catalog, oauth, store
from robothor.connections.errors import (
    AccountInactive,
    AppSetupProblem,
    ConnectionsError,
    NotConnected,
    NotSetUp,
    SignInRefused,
    SignInRequired,
    TemporarilyUnavailable,
    UnknownConnector,
)
from robothor.connections.store import Owner, Pending, Tokens
from robothor.rooms.keys import canonical_uuid

if TYPE_CHECKING:
    from robothor.connections.catalog import Connector

logger = logging.getLogger(__name__)

#: How long a caller waits for another caller's renewal.
WAIT_SECONDS = 25.0
#: How long looking an app up, or telling it to forget tokens, may take in all.
LOOKUP_SECONDS = 20.0
SAVE_TRIES = 5
SAVE_PAUSE_SECONDS = 0.5

#: Renewals under way in this process, held so that none is garbage collected.
_renewals: set[asyncio.Task[None]] = set()


@dataclass(frozen=True)
class Account:
    """Which account at the other app a connection is for, as far as is known."""

    #: What the app calls it. May be empty.
    label: str
    connected_at: datetime | None

    def same_as(self, other: Account) -> bool:
        """The same sign-in, or a later one to an account of the same name. Where
        the app gives no name a new sign-in may be to anyone, and is not the same."""
        return self.connected_at == other.connected_at or (
            bool(self.label) and self.label == other.label
        )


@dataclass(frozen=True)
class UsableToken:
    """A bearer token and the only address it may be sent to."""

    access_token: str = field(repr=False)
    mcp_url: str
    connector: str
    account: Account


@dataclass(frozen=True)
class Listed:
    """One app as its owner sees it. Holds no token."""

    connector: str
    name: str
    #: connected, needs_sign_in, not_connected, or not_offered (an admin removed
    #: the app or took it from their role; the person can still disconnect).
    state: str
    label: str = ""
    scopes: list[str] = field(default_factory=list)
    connected_at: datetime | None = None
    #: What the admin says of the app.
    description: str = ""

    @property
    def account(self) -> Account:
        return Account(self.label, self.connected_at)


@dataclass(frozen=True)
class Started:
    authorization_url: str = field(repr=False)
    expires_at: datetime


def _owner(tenant_id: str, user_id: str, connector_id: str) -> Owner:
    person = canonical_uuid(user_id)
    if not tenant_id or person is None:
        raise AccountInactive
    return Owner(tenant_id, person, connector_id)


def _offered_to(owner: Owner) -> Connector:
    """The app, if this person's role may use it now."""
    role = store.active_role(owner.tenant_id, owner.user_id)
    connector = catalog.get(owner.tenant_id, owner.connector)
    if not connector.is_for(role):
        raise UnknownConnector
    return connector


async def offered_to(tenant_id: str, user_id: str, connector_id: str) -> Connector:
    return await asyncio.to_thread(_offered_to, _owner(tenant_id, user_id, connector_id))


def _look(owner: Owner) -> tuple[Connector, store.Row, Tokens]:
    """The connection if it may be used at all, right now."""
    connector = _offered_to(owner)
    row = store.current(owner)
    if row.state != "connected":
        raise SignInRequired
    held = store.open_tokens(owner, row)
    if (held.mcp_url, held.client_id) != (connector.mcp_url, connector.client_id) or (
        not any(issuers_match(held.issuer, s) for s in connector.authorization_servers)
    ):
        # Given for other addresses than the catalogue has now.
        store.lost(owner, row.rev)
        raise SignInRequired
    return connector, row, held


async def usable_token(
    tenant_id: str, user_id: str, connector_id: str, *, rejected: str | None = None
) -> UsableToken:
    """A token that works now, renewed first if it has ended.

    ``rejected`` is a token the app just answered 401 to. If it is still the
    stored one it is renewed; pass it once per call, not in a loop.

    Raises a :class:`~robothor.connections.errors.ConnectionsError` whose
    ``message`` can be shown to the person.
    """
    owner = _owner(tenant_id, user_id, connector_id)
    give_up = time.monotonic() + WAIT_SECONDS
    pause = 0.05
    renewed_here = False
    while True:
        connector, row, held = await asyncio.to_thread(_look, owner)
        if renewed_here or (row.live and held.access != rejected):
            account = Account(row.label, row.connected_at)
            return UsableToken(held.access, connector.mcp_url, connector.id, account)
        if not row.renewing:
            if held.refresh is None:
                await asyncio.to_thread(store.lost, owner, row.rev)
                raise SignInRequired
            secret = await asyncio.to_thread(catalog.client_secret, tenant_id, connector_id)
            claimed = await asyncio.to_thread(store.claim, owner, row.rev)
            if claimed is not None:
                await _renew(owner, connector, held, secret, claimed)
                renewed_here = True
                continue
        if time.monotonic() > give_up:
            raise TemporarilyUnavailable
        await asyncio.sleep(pause)
        pause = min(pause * 2, 0.5)


async def _renew(
    owner: Owner, connector: Connector, held: Tokens, secret: str | None, claimed: int
) -> None:
    """Run the renewal to its end even if the caller is stopped half way: a new
    pair that nobody saves is a lost connection."""
    task = asyncio.create_task(_renewal(owner, connector, held, secret, claimed))
    _renewals.add(task)
    task.add_done_callback(_renewed)
    await asyncio.shield(task)


def _renewed(task: asyncio.Task[None]) -> None:
    _renewals.discard(task)
    if not task.cancelled():
        task.exception()  # seen here, in case the caller has gone


async def _renewal(
    owner: Owner, connector: Connector, held: Tokens, secret: str | None, claimed: int
) -> None:
    try:
        grant = await oauth.refresh(connector, held, secret)
    except oauth.GrantRefused:
        logger.warning("connections: a sign-in to %s has ended", connector.id)
        await asyncio.to_thread(store.lost, owner, claimed)
        raise SignInRequired from None
    except oauth.NoAnswer:
        # The refresh token may be spent. Leave the claim to lapse, so that
        # nobody sends it again while the app may still be working on it.
        raise
    except (AppSetupProblem, TemporarilyUnavailable):
        await asyncio.to_thread(store.release, owner, claimed)
        raise
    await _keep(
        owner,
        connector,
        replace(held, access=grant.access, refresh=grant.refresh or held.refresh),
        secret,
        claimed,
        grant,
    )


async def _keep(
    owner: Owner,
    connector: Connector,
    tokens: Tokens,
    secret: str | None,
    claimed: int,
    grant: oauth.Grant,
) -> None:
    for attempt in range(1, SAVE_TRIES + 1):
        try:
            saved = await asyncio.to_thread(
                store.renewed,
                owner,
                claimed,
                tokens,
                scopes=grant.scopes,
                expires_at=ends_at(grant),
            )
            break
        except Exception as exc:  # noqa: BLE001 - this pair exists nowhere else: try again
            logger.warning(
                "connections: could not save a renewed sign-in to %s (%s), try %d of %d",
                owner.connector,
                type(exc).__name__,
                attempt,
                SAVE_TRIES,
            )
        await asyncio.sleep(SAVE_PAUSE_SECONDS * attempt)
    else:
        raise TemporarilyUnavailable
    if not saved and await asyncio.to_thread(store.load, owner) is None:
        # The person disconnected meanwhile: this pair must not outlive that.
        await oauth.revoke(connector, tokens, secret)


def ends_at(grant: oauth.Grant) -> datetime | None:
    if grant.expires_in is None:
        return None
    return datetime.now(UTC) + timedelta(seconds=grant.expires_in)


def listing(tenant_id: str, user_id: str) -> list[Listed]:
    """Every app offered to this person, and their own connection to it. Blocking."""
    person = _owner(tenant_id, user_id, "").user_id
    mine = {row.connector: row for row in store.for_person(tenant_id, person)}
    role = store.active_role(tenant_id, person)
    offered = {c.id: c for c in catalog.offered(tenant_id) if c.is_for(role)}
    found = []
    for connector_id in sorted({*offered, *mine}):
        row, app = mine.get(connector_id), offered.get(connector_id)
        name, description = (app.name, app.description) if app else (connector_id, "")
        if row is None:
            found.append(Listed(connector_id, name, "not_connected", description=description))
            continue
        found.append(
            Listed(
                connector_id,
                name,
                row.state if app else "not_offered",
                row.label,
                row.scopes,
                row.connected_at,
                description,
            )
        )
    return found


def _redirect_url() -> str:
    from robothor.settings import get_settings

    url = get_settings().auth.connections_redirect_url.strip()
    if catalog.origin(url) is None:
        raise NotSetUp
    return url


async def start(tenant_id: str, user_id: str, connector_id: str) -> Started:
    """Begin a sign-in. The person's browser goes to ``authorization_url``."""
    owner = _owner(tenant_id, user_id, connector_id)
    connector = await asyncio.to_thread(_offered_to, owner)
    secret = await asyncio.to_thread(catalog.client_secret, tenant_id, connector_id)
    redirect = _redirect_url()
    try:
        async with asyncio.timeout(LOOKUP_SECONDS):
            resource, issuer = await oauth.resource(connector)
            where = await oauth.server(connector, issuer)
    except TimeoutError:
        raise TemporarilyUnavailable from None
    if not where.s256 or not connector.may_call(where.authorization_endpoint):
        logger.warning("connections: %s's sign-in server cannot be used safely", connector.id)
        raise TemporarilyUnavailable
    oauth.client_proof(connector, secret, where.token_auth)  # or nobody is sent away
    pkce = PKCEParameters.generate()
    state = secrets.token_urlsafe(32)
    ends = await asyncio.to_thread(
        store.begin,
        owner,
        state,
        Pending(
            verifier=pkce.code_verifier,
            redirect=redirect,
            mcp_url=connector.mcp_url,
            resource=resource,
            issuer=issuer,
            client_id=connector.client_id,
            scopes=connector.scopes,
            names_itself=where.names_itself,
        ),
    )
    params = {
        "response_type": "code",
        "client_id": connector.client_id,
        "redirect_uri": redirect,
        "state": state,
        "code_challenge": pkce.code_challenge,
        "code_challenge_method": "S256",
        "resource": resource,
    }
    if connector.scopes:
        params["scope"] = " ".join(connector.scopes)
    return Started(oauth.authorization_url(where, **params), ends)


async def finish(
    tenant_id: str,
    user_id: str,
    *,
    state: str,
    code: str | None = None,
    iss: str | None = None,
    error: str | None = None,
) -> Listed:
    """Take the answer the browser brought back. Only the person who started the
    sign-in can finish it, once."""
    person = _owner(tenant_id, user_id, "").user_id
    await asyncio.to_thread(store.active_role, tenant_id, person)
    taken = await asyncio.to_thread(store.take, tenant_id, person, state)
    if taken is None:
        raise SignInRefused("This sign-in has ended or is not yours. Start it again.")
    owner, pending = taken
    if (iss is None and pending.names_itself) or (
        iss is not None and not issuers_match(iss, pending.issuer)
    ):
        raise SignInRefused
    if error or not code:
        raise SignInRefused("The other app did not allow this sign-in.")
    connector = await asyncio.to_thread(_offered_to, owner)
    if (connector.mcp_url, connector.client_id) != (pending.mcp_url, pending.client_id):
        raise SignInRefused
    secret = await asyncio.to_thread(catalog.client_secret, tenant_id, owner.connector)
    try:
        grant = await oauth.exchange(
            connector,
            pending.issuer,
            secret,
            code=code,
            verifier=pending.verifier,
            redirect=pending.redirect,
            resource=pending.resource,
        )
    except oauth.GrantRefused:
        raise SignInRefused from None
    tokens = Tokens(
        access=grant.access,
        refresh=grant.refresh,
        mcp_url=connector.mcp_url,
        resource=pending.resource,
        issuer=pending.issuer,
        client_id=connector.client_id,
    )
    scopes = pending.scopes if grant.scopes is None else grant.scopes
    try:
        await asyncio.to_thread(
            store.save,
            owner,
            tokens,
            label=grant.label,
            scopes=scopes,
            expires_at=ends_at(grant),
        )
    except AccountInactive:
        await oauth.revoke(connector, tokens, secret)
        raise
    return Listed(
        connector.id, connector.name, "connected", grant.label, scopes, datetime.now(UTC),
        connector.description,
    )  # fmt: skip


async def disconnect(tenant_id: str, user_id: str, connector_id: str) -> bool:
    """Delete the tokens, then ask the app to end them. Returns whether it did;
    the connection is gone here either way."""
    owner = _owner(tenant_id, user_id, connector_id)
    found, held = await asyncio.to_thread(store.delete, owner)
    if not found:
        raise NotConnected
    if held is None:
        return False
    try:
        connector = await asyncio.to_thread(catalog.get, tenant_id, connector_id)
        if held.client_id != connector.client_id:
            return False  # given to a client Genus no longer is there
        secret = await asyncio.to_thread(catalog.client_secret, tenant_id, connector_id)
        async with asyncio.timeout(LOOKUP_SECONDS):
            return await oauth.revoke(connector, held, secret)
    except (ConnectionsError, TimeoutError):
        return False
