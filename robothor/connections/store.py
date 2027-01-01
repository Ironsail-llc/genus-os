"""The rows behind a person's connections. Blocking; call off the event loop.

Every statement names the tenant and the person, and runs bound to that tenant,
so row-level security refuses what a wrong WHERE would let through.
"""

from __future__ import annotations

import hashlib
import json
import logging
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from psycopg2.extras import RealDictCursor

from robothor.autonomy.store import AutonomyStore
from robothor.connections.errors import AccountInactive, CannotOpen, NotConnected, NotSetUp
from robothor.connections.seal import Keyring, connection_record, seal, unseal
from robothor.db import connection

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime

logger = logging.getLogger(__name__)


#: A token with less than this left is renewed before it is used.
RENEW_BEFORE_SECONDS = 30
#: How long a renewal may take, its requests and save included. Past this the
#: process that claimed it is taken for dead and another may try.
RENEWAL_SECONDS = 90

#: How long a person has to finish signing in.
SIGN_IN_SECONDS = 600


@dataclass(frozen=True)
class Owner:
    """Whose connection, and to what. ``user_id`` is a ``user_accounts`` id."""

    tenant_id: str
    user_id: str
    connector: str


@dataclass(frozen=True)
class Tokens:
    """What is sealed. The addresses are in the seal with the tokens: a changed
    catalogue entry must not send a person's token somewhere new."""

    access: str = field(repr=False)
    refresh: str | None = field(repr=False)
    mcp_url: str
    resource: str
    issuer: str
    client_id: str


@dataclass(frozen=True)
class Pending:
    """A sign-in under way: what its answer must match."""

    verifier: str = field(repr=False)
    redirect: str
    mcp_url: str
    resource: str
    issuer: str
    client_id: str
    scopes: list[str]
    #: The sign-in server promised to name itself in its answer.
    names_itself: bool


@dataclass(frozen=True)
class Row:
    connector: str
    label: str
    scopes: list[str]
    state: str
    connected_at: datetime
    rev: int
    #: The access token has not ended (as far as the app said).
    live: bool
    #: Some process is renewing it now.
    renewing: bool
    sealed: bytes | None = field(repr=False)


_RENEWING = (
    "(refresh_started_at IS NOT NULL AND "
    f"refresh_started_at > clock_timestamp() - interval '{RENEWAL_SECONDS} seconds')"
)
_COLUMNS = (
    "connector, account_label AS label, scopes, state, connected_at, rev, sealed_tokens AS sealed, "
    "(expires_at IS NULL OR "
    f"expires_at > clock_timestamp() + interval '{RENEW_BEFORE_SECONDS} seconds') AS live, "
    f"{_RENEWING} AS renewing"
)
_MINE = "tenant_id = %s AND user_id = %s::uuid AND connector = %s"


def _key(owner: Owner) -> tuple[str, str, str]:
    return owner.tenant_id, owner.user_id, owner.connector


@contextmanager
def _cursor(tenant_id: str) -> Iterator[Any]:
    with (
        connection.tenant_scope(tenant_id),
        connection.get_connection() as conn,
        conn.cursor(cursor_factory=RealDictCursor) as cur,
    ):
        yield cur


def keyring() -> Keyring:
    try:
        return AutonomyStore().resource_keyring()
    except (FileNotFoundError, PermissionError) as exc:
        logger.error("connections: the vault key cannot be read: %s", exc)
    raise NotSetUp


def _row(found: dict[str, Any]) -> Row:
    sealed = found["sealed"]
    return Row(**{**found, "sealed": bytes(sealed) if sealed is not None else None})


def _seal(owner: Owner, tokens: Tokens) -> bytes:
    return seal(
        json.dumps(asdict(tokens)),
        keyring(),
        owner.tenant_id,
        owner.user_id,
        connection_record(owner.connector),
    )


def open_tokens(owner: Owner, row: Row) -> Tokens:
    """Raises :class:`CannotOpen` for a row that was not sealed for ``owner``."""
    text = row.sealed and unseal(
        row.sealed,
        keyring()[1],
        owner.tenant_id,
        owner.user_id,
        connection_record(owner.connector),
    )
    if not text:
        logger.warning("connections: a stored sign-in to %s does not open", owner.connector)
        raise CannotOpen
    return Tokens(**json.loads(text))


def load(owner: Owner) -> Row | None:
    with _cursor(owner.tenant_id) as cur:
        cur.execute(f"SELECT {_COLUMNS} FROM user_connections WHERE {_MINE}", _key(owner))
        found = cur.fetchone()
    return _row(found) if found else None


def active_role(tenant_id: str, user_id: str) -> str:
    """The role this person has now. Raises :class:`AccountInactive`."""
    with _cursor(tenant_id) as cur:
        return _require_active(cur, tenant_id, user_id)


def _require_active(cur: Any, tenant_id: str, user_id: str) -> str:
    cur.execute(
        "SELECT role FROM user_accounts WHERE tenant_id = %s AND id = %s::uuid AND status = 'active'",
        (tenant_id, user_id),
    )
    found = cur.fetchone()
    if found is None:
        raise AccountInactive
    return str(found["role"])


def current(owner: Owner) -> Row:
    """The connection as it is now, for an account that is active now."""
    with _cursor(owner.tenant_id) as cur:
        _require_active(cur, owner.tenant_id, owner.user_id)
        cur.execute(f"SELECT {_COLUMNS} FROM user_connections WHERE {_MINE}", _key(owner))
        found = cur.fetchone()
    if not found:
        raise NotConnected
    return _row(found)


def claim(owner: Owner, rev: int) -> int | None:
    """Claim the one renewal of revision ``rev``, read from a row that was not being
    renewed. Returns the claim, or None when the row has changed since: a claim
    changes it too."""
    with _cursor(owner.tenant_id) as cur:
        cur.execute(
            "UPDATE user_connections SET refresh_started_at = clock_timestamp(), rev = rev + 1 "
            f"WHERE {_MINE} AND rev = %s AND state = 'connected' "
            "RETURNING rev",
            (*_key(owner), rev),
        )
        found = cur.fetchone()
    return int(found["rev"]) if found else None


def renewed(
    owner: Owner,
    claimed: int,
    tokens: Tokens,
    *,
    scopes: list[str] | None,
    expires_at: datetime | None,
) -> bool:
    """Keep the new pair. False when the claim is no longer ours: the person
    disconnected or signed in again meanwhile."""
    with _cursor(owner.tenant_id) as cur:
        cur.execute(
            "UPDATE user_connections SET sealed_tokens = %s, expires_at = %s, "
            "scopes = COALESCE(%s, scopes), refresh_started_at = NULL, rev = rev + 1, "
            f"updated_at = now() WHERE {_MINE} AND rev = %s",
            (_seal(owner, tokens), expires_at, scopes, *_key(owner), claimed),
        )
        return bool(cur.rowcount)


def release(owner: Owner, claimed: int) -> None:
    """Give the claim up: the refresh token was not spent."""
    with _cursor(owner.tenant_id) as cur:
        cur.execute(
            f"UPDATE user_connections SET refresh_started_at = NULL WHERE {_MINE} AND rev = %s",
            (*_key(owner), claimed),
        )


def lost(owner: Owner, rev: int) -> None:
    """These tokens are no good any more: drop them and ask for a new sign-in."""
    with _cursor(owner.tenant_id) as cur:
        cur.execute(
            "UPDATE user_connections SET state = 'needs_sign_in', sealed_tokens = NULL, "
            "expires_at = NULL, refresh_started_at = NULL, rev = rev + 1, updated_at = now() "
            f"WHERE {_MINE} AND rev = %s",
            (*_key(owner), rev),
        )


def for_person(tenant_id: str, user_id: str) -> list[Row]:
    with _cursor(tenant_id) as cur:
        cur.execute(
            f"SELECT {_COLUMNS} FROM user_connections "
            "WHERE tenant_id = %s AND user_id = %s::uuid ORDER BY connector",
            (tenant_id, user_id),
        )
        return [_row(found) for found in cur.fetchall()]


def save(
    owner: Owner, tokens: Tokens, *, label: str, scopes: list[str], expires_at: datetime | None
) -> None:
    """Keep a new sign-in, replacing an older one. Only for an active account."""
    with _cursor(owner.tenant_id) as cur:
        cur.execute(
            "INSERT INTO user_connections AS c "
            "(tenant_id, user_id, connector, account_label, scopes, sealed_tokens, expires_at, "
            " state) "
            "SELECT tenant_id, id, %s, %s, %s, %s, %s, 'connected' FROM user_accounts "
            "WHERE tenant_id = %s AND id = %s::uuid AND status = 'active' "
            "ON CONFLICT (tenant_id, user_id, connector) DO UPDATE SET "
            "account_label = EXCLUDED.account_label, scopes = EXCLUDED.scopes, "
            "sealed_tokens = EXCLUDED.sealed_tokens, expires_at = EXCLUDED.expires_at, "
            "state = 'connected', refresh_started_at = NULL, rev = c.rev + 1, "
            "connected_at = now(), updated_at = now()",
            (
                owner.connector,
                label,
                scopes,
                _seal(owner, tokens),
                expires_at,
                owner.tenant_id,
                owner.user_id,
            ),
        )
        if cur.rowcount != 1:
            raise AccountInactive


def begin(owner: Owner, state: str, pending: Pending) -> datetime:
    """Remember a started sign-in; only a hash of ``state`` is kept. Returns when
    it ends. It replaces an unfinished one for the same app."""
    with _cursor(owner.tenant_id) as cur:
        cur.execute(
            "INSERT INTO connection_sign_ins "
            "(tenant_id, user_id, connector, state_hash, sealed, expires_at) "
            f"VALUES (%s, %s, %s, %s, %s, now() + interval '{SIGN_IN_SECONDS} seconds') "
            "ON CONFLICT (tenant_id, user_id, connector) DO UPDATE SET "
            "state_hash = EXCLUDED.state_hash, sealed = EXCLUDED.sealed, "
            "expires_at = EXCLUDED.expires_at RETURNING expires_at",
            (
                *_key(owner),
                _hash(state),
                seal(
                    json.dumps(asdict(pending)),
                    keyring(),
                    owner.tenant_id,
                    owner.user_id,
                    _sign_in_record(owner.connector),
                ),
            ),
        )
        ends: datetime = cur.fetchone()["expires_at"]
    return ends


def take(tenant_id: str, user_id: str, state: str) -> tuple[Owner, Pending] | None:
    """The sign-in this person started with ``state``, once. None when there is
    none, it has ended, or somebody else started it (theirs is left alone)."""
    with _cursor(tenant_id) as cur:
        cur.execute(
            "DELETE FROM connection_sign_ins WHERE state_hash = %s AND tenant_id = %s "
            "AND user_id = %s::uuid RETURNING connector, sealed, expires_at > now() AS live",
            (_hash(state), tenant_id, user_id),
        )
        found = cur.fetchone()
    if not found or not found["live"]:
        return None
    text = unseal(
        bytes(found["sealed"]),
        keyring()[1],
        tenant_id,
        user_id,
        _sign_in_record(found["connector"]),
    )
    if text is None:
        return None
    return Owner(tenant_id, user_id, found["connector"]), Pending(**json.loads(text))


def _hash(state: str) -> bytes:
    return hashlib.sha256(state.encode()).digest()


def _sign_in_record(connector: str) -> str:
    return f"sign-in:{connector}"


def delete(owner: Owner) -> tuple[bool, Tokens | None]:
    """Forget a connection and any sign-in under way. Returns whether there was
    one, and its tokens (if they can be opened) for the other app to revoke. The
    rows are gone by then, so a vault key that cannot be read is no failure."""
    with _cursor(owner.tenant_id) as cur:
        cur.execute(f"DELETE FROM connection_sign_ins WHERE {_MINE}", _key(owner))
        cur.execute(f"DELETE FROM user_connections WHERE {_MINE} RETURNING {_COLUMNS}", _key(owner))
        found = cur.fetchone()
    if not found:
        return False, None
    try:
        return True, open_tokens(owner, _row(found))
    except (CannotOpen, NotSetUp):
        return True, None
