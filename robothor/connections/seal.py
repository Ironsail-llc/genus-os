"""Sealing for connection rows: the personal vault's envelope and keyring.

The seal is bound to the tenant, the person and what the row is for, so bytes
moved to any other row fail to open. Personal vault resources use the owner
``person:<id>``; ``account:<id>`` keeps the two apart.
"""

from __future__ import annotations

from typing import Any

from robothor.autonomy.crypto import open_resource, seal_resource
from robothor.autonomy.models import Scope

Keyring = tuple[str, dict[str, bytes]]


def _scope(tenant_id: str, user_id: str) -> Scope:
    return Scope(tenant_id=tenant_id, owner_id=f"account:{user_id}")


def seal(value: str, ring: Keyring, tenant_id: str, user_id: str, record: str) -> bytes:
    key_id, keys = ring
    return seal_resource(value, keys, key_id, _scope(tenant_id, user_id), record)


def unseal(
    blob: bytes, keys: dict[str, bytes], tenant_id: str, user_id: str, record: str
) -> str | None:
    """The sealed text, or None when these bytes were not sealed for this row."""
    try:
        return open_resource(blob, keys, _scope(tenant_id, user_id), record)
    except Exception:  # noqa: BLE001 - damaged, moved or under an unknown key: all "no"
        return None


def connection_record(connector: str) -> str:
    return f"connection:{connector}"


def reseal_connections(cur: Any, keys: dict[str, bytes], key_id: str) -> tuple[int, int]:
    """Seal every connection under ``key_id``, in the caller's rotation.

    Returns ``(resealed, left)``. A row that does not open is left as it is: it
    was no use before the rotation, and must not stop everyone else's.
    """
    cur.execute("SELECT to_regclass('user_connections') IS NOT NULL AS present")
    if not cur.fetchone()["present"]:
        return 0, 0
    cur.execute(
        "SELECT tenant_id, user_id::text AS user_id, connector, sealed_tokens "
        "FROM user_connections WHERE sealed_tokens IS NOT NULL FOR UPDATE"
    )
    done = left = 0
    for row in cur.fetchall():
        who = (row["tenant_id"], row["user_id"], connection_record(row["connector"]))
        value = unseal(bytes(row["sealed_tokens"]), keys, *who)
        if value is None:
            left += 1
            continue
        cur.execute(
            "UPDATE user_connections SET sealed_tokens = %s "
            "WHERE tenant_id = %s AND user_id = %s::uuid AND connector = %s",
            (seal(value, (key_id, keys), *who), row["tenant_id"], row["user_id"], row["connector"]),
        )
        done += 1
    return done, left
