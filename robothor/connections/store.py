"""The rows behind a person's connections. Blocking; call off the event loop.

Every statement names the tenant and the person, and runs bound to that tenant,
so row-level security refuses what a wrong WHERE would let through.
"""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from psycopg2.extras import RealDictCursor

from robothor.autonomy.store import AutonomyStore
from robothor.connections.errors import AccountInactive, CannotOpen
from robothor.connections.seal import Keyring, connection_record, seal, unseal
from robothor.db import connection

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime

logger = logging.getLogger(__name__)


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
class Row:
    connector: str
    label: str
    scopes: list[str]
    state: str
    connected_at: datetime
    rev: int
    sealed: bytes | None = field(repr=False)


_COLUMNS = (
    "connector, account_label AS label, scopes, state, connected_at, rev, sealed_tokens AS sealed"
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


def _keyring() -> Keyring:
    return AutonomyStore().resource_keyring()


def _row(found: dict[str, Any]) -> Row:
    sealed = found["sealed"]
    return Row(**{**found, "sealed": bytes(sealed) if sealed is not None else None})


def _seal(owner: Owner, tokens: Tokens) -> bytes:
    return seal(
        json.dumps(asdict(tokens)),
        _keyring(),
        owner.tenant_id,
        owner.user_id,
        connection_record(owner.connector),
    )


def open_tokens(owner: Owner, row: Row) -> Tokens:
    """Raises :class:`CannotOpen` for a row that was not sealed for ``owner``."""
    text = row.sealed and unseal(
        row.sealed,
        _keyring()[1],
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


def delete(owner: Owner) -> tuple[bool, Tokens | None]:
    """Forget a connection and any sign-in under way. Returns whether there was
    one, and its tokens (if they open) for the other app to revoke."""
    with _cursor(owner.tenant_id) as cur:
        cur.execute(f"DELETE FROM connection_sign_ins WHERE {_MINE}", _key(owner))
        cur.execute(f"DELETE FROM user_connections WHERE {_MINE} RETURNING {_COLUMNS}", _key(owner))
        found = cur.fetchone()
    if not found:
        return False, None
    try:
        return True, open_tokens(owner, _row(found))
    except CannotOpen:
        return True, None
