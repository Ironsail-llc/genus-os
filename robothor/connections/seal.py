"""Sealing for connections: the personal vault's envelope and keyring.

The seal is bound to the tenant, the person and what the row is for, so bytes
moved to any other row fail to open. Personal vault resources use the owner
``person:<id>``; ``account:<id>`` keeps the two apart. An app's client secret
belongs to no person: its owner is ``app``.
"""

from __future__ import annotations

from typing import Any

from robothor.autonomy.crypto import open_resource, seal_resource
from robothor.autonomy.models import Scope

Keyring = tuple[str, dict[str, bytes]]


def _scope(tenant_id: str, user_id: str | None) -> Scope:
    return Scope(tenant_id=tenant_id, owner_id="app" if user_id is None else f"account:{user_id}")


def seal(value: str, ring: Keyring, tenant_id: str, user_id: str | None, record: str) -> bytes:
    """``user_id`` is None for what belongs to the app and not to a person."""
    key_id, keys = ring
    return seal_resource(value, keys, key_id, _scope(tenant_id, user_id), record)


def unseal(
    blob: bytes, keys: dict[str, bytes], tenant_id: str, user_id: str | None, record: str
) -> str | None:
    """The sealed text, or None when these bytes were not sealed for this row."""
    try:
        return open_resource(blob, keys, _scope(tenant_id, user_id), record)
    except Exception:  # noqa: BLE001 - damaged, moved or under an unknown key: all "no"
        return None


def connection_record(connector: str) -> str:
    return f"connection:{connector}"


def client_secret_record(connector: str) -> str:
    return f"client-secret:{connector}"


def reseal_connections(cur: Any, keys: dict[str, bytes], key_id: str) -> tuple[int, int]:
    """Seal every connection and client secret under ``key_id``, in the caller's
    rotation.

    Returns ``(resealed, left)``. A row that does not open is left as it is: it
    was no use before the rotation, and must not stop everyone else's.
    """
    cur.execute("SELECT to_regclass('user_connections') IS NOT NULL AS present")
    if not cur.fetchone()["present"]:
        return 0, 0
    done = left = 0

    def again(row: Any, user_id: str | None, record: str) -> bytes | None:
        nonlocal done, left
        value = unseal(bytes(row["sealed"]), keys, row["tenant_id"], user_id, record)
        if value is None:
            left += 1
            return None
        done += 1
        return seal(value, (key_id, keys), row["tenant_id"], user_id, record)

    cur.execute(
        "SELECT tenant_id, user_id::text AS user_id, connector, sealed_tokens AS sealed "
        "FROM user_connections WHERE sealed_tokens IS NOT NULL FOR UPDATE"
    )
    for row in cur.fetchall():
        sealed = again(row, row["user_id"], connection_record(row["connector"]))
        if sealed is not None:
            cur.execute(
                "UPDATE user_connections SET sealed_tokens = %s "
                "WHERE tenant_id = %s AND user_id = %s::uuid AND connector = %s",
                (sealed, row["tenant_id"], row["user_id"], row["connector"]),
            )
    cur.execute(
        "SELECT tenant_id, connector, sealed_client_secret AS sealed "
        "FROM connector_catalog WHERE sealed_client_secret IS NOT NULL FOR UPDATE"
    )
    for row in cur.fetchall():
        sealed = again(row, None, client_secret_record(row["connector"]))
        if sealed is not None:
            cur.execute(
                "UPDATE connector_catalog SET sealed_client_secret = %s "
                "WHERE tenant_id = %s AND connector = %s",
                (sealed, row["tenant_id"], row["connector"]),
            )
    return done, left
