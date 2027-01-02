"""
CRM Data Access Layer — PostgreSQL CRUD for all CRM entities.

All operations use soft deletes (deleted_at). All mutations are audit-logged.
Response shapes are defined in robothor.crm.models.

Multi-tenant: every function accepts ``tenant_id`` (default from ``ROBOTHOR_DEFAULT_TENANT`` env var).

Usage:
    from robothor.crm.dal import create_person, search_people, get_person

    person_id = create_person("Jane", "Smith", email="jane@example.com")
    people = search_people("Jane")
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from contextvars import ContextVar, Token
from datetime import UTC, datetime, timedelta
from itertools import zip_longest
from typing import TYPE_CHECKING, Any

import psycopg2.errors
from psycopg2.extras import RealDictCursor

if TYPE_CHECKING:
    from collections.abc import Iterable

    from robothor.identity.scope import DataScope

from robothor.constants import BENCHMARK_DIGEST_NOTIFICATION_TYPE, SANDBOX_DENIAL_PREFIX
from robothor.constants import DEFAULT_TENANT as DEFAULT_TENANT
from robothor.crm import hooks
from robothor.crm.models import (
    affiliation_to_dict,
    company_to_dict,
    conversation_to_dict,
    history_to_dict,
    note_to_dict,
    notification_to_dict,
    person_to_dict,
    routine_to_dict,
    task_to_dict,
    tenant_to_dict,
)
from robothor.crm.tenant_domains import (
    SsoDomainConflictError,
    normalize_sso_domains,
    sso_domains_of,
)
from robothor.crm.validation import (
    COMPANY_BLOCKLIST,
    normalize_email,
    scrub_null_string,
    validate_budget,
    validate_person_input,
)
from robothor.db import effect_writes
from robothor.db.connection import get_connection as get_connection
from robothor.goals.compat import task_gate
from robothor.sanitize import sanitize_log

logger = logging.getLogger(__name__)


# ── Benchmark sandbox ────────────────────────────────────────────────
# The DAL cannot see the engine's ToolContext (layering: crm must stay
# importable without the engine), so the engine's tool dispatch sets this
# ContextVar for the duration of a benchmark tool call. DAL paths that
# create operator-facing state (session goals today) check it and refuse,
# so benchmark fixture text can never materialize as a real escalation.
# ContextVar keeps the flag per-asyncio-task and it survives
# ``asyncio.to_thread`` (which copies the calling context).
_benchmark_sandbox: ContextVar[bool] = ContextVar("crm_benchmark_sandbox", default=False)


def set_benchmark_sandbox(active: bool = True) -> Token[bool]:
    """Mark the current context as a benchmark sandbox; returns a reset token."""
    return _benchmark_sandbox.set(active)


def reset_benchmark_sandbox(token: Token[bool]) -> None:
    """Restore the prior sandbox state. Pair every set with one reset."""
    _benchmark_sandbox.reset(token)


def benchmark_sandbox_active() -> bool:
    """True while the current context belongs to a benchmark tool call."""
    return _benchmark_sandbox.get()


def _safe_audit(operation: str, entity_type: str, entity_id: str | None, **kwargs: Any) -> None:
    """Wrap audit logging so it never propagates exceptions."""
    try:
        from robothor.audit.logger import log_crm_mutation

        log_crm_mutation(operation, entity_type, entity_id, **kwargs)
    except Exception as e:
        logger.warning("Audit call failed (non-fatal): %s", e)


def _keep_memory_link(tenant_id: str, kind: str, record_id: str | None) -> None:
    """Keep the record's memory node linked and named. Never fails the CRM write.

    One cheap upsert after the CRM commit. Writes that bypass the DAL, and any
    failure here, are caught up by the nightly identity sync.
    """
    if not record_id:
        return
    try:
        hooks.sync_crm_record(tenant_id, kind, record_id)
    except Exception as e:
        logger.warning(
            "memory link for %s %s skipped (non-fatal): %s", kind, sanitize_log(record_id), e
        )


def _record_memory_merge(tenant_id: str, kind: str, keeper_id: str, loser_id: str) -> None:
    """Tell memory identity the loser's node now resolves to the keeper's."""
    try:
        hooks.record_crm_merge(tenant_id, kind, keeper_id, loser_id)
    except Exception as e:
        logger.warning(
            "memory merge record for %s %s skipped (non-fatal): %s",
            kind,
            sanitize_log(loser_id),
            e,
        )


# ─── People ──────────────────────────────────────────────────────────────


def search_people(
    name: str,
    tenant_id: str = DEFAULT_TENANT,
    prefer_owner: bool = False,
    *,
    scope: DataScope | None = None,
) -> list[dict[str, Any]]:
    """Search people by name (ILIKE on first_name/last_name).

    When ``prefer_owner=True``, the operator's row (if any) is sorted first
    so bare first-name matches resolve to the operator before other contacts
    sharing the name. See :func:`get_owner_person`.

    ``scope``: ``crm_people`` has no ``person_id`` column — it IS the person
    row — so there is no org-general carve-out here. A restricted scope
    (``scope.restricted``) limits results to the caller's own row
    (``p.id = scope.person_id``); ``scope=None`` or ``scope.restricted=False``
    is unaffected (pre-Task-5 behavior, every existing caller).
    """
    owner_id = get_owner_person(tenant_id)["id"] if prefer_owner else None
    if prefer_owner and owner_id is None:
        # No owner configured — fall through to normal ordering.
        prefer_owner = False

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        pattern = f"%{name}%"
        own_row_clause = ""
        own_row_params: tuple[Any, ...] = ()
        if scope is not None and scope.restricted:
            own_row_clause = " AND p.id = %s"
            own_row_params = (scope.person_id,)
        if prefer_owner:
            cur.execute(
                f"""
                SELECT p.*, c.name AS company_name
                FROM crm_people p
                LEFT JOIN crm_companies c ON c.id = p.company_id
                WHERE p.deleted_at IS NULL AND p.tenant_id = %s
                  AND (p.first_name ILIKE %s OR p.last_name ILIKE %s){own_row_clause}
                ORDER BY (CASE WHEN p.id = %s THEN 0 ELSE 1 END),
                         p.updated_at DESC
                LIMIT 50
            """,
                (tenant_id, pattern, pattern, *own_row_params, owner_id),
            )
        else:
            cur.execute(
                f"""
                SELECT p.*, c.name AS company_name
                FROM crm_people p
                LEFT JOIN crm_companies c ON c.id = p.company_id
                WHERE p.deleted_at IS NULL AND p.tenant_id = %s
                  AND (p.first_name ILIKE %s OR p.last_name ILIKE %s){own_row_clause}
                ORDER BY p.updated_at DESC
                LIMIT 50
            """,
                (tenant_id, pattern, pattern, *own_row_params),
            )
        return [person_to_dict(r) for r in cur.fetchall()]


def create_person(
    first_name: str,
    last_name: str = "",
    email: str | None = None,
    phone: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> str | None:
    """Create a person. Returns person UUID, or None if blocked/invalid."""
    valid, reason = validate_person_input(first_name, last_name, email)
    if not valid:
        logger.info("Blocked create_person(%s %s): %s", first_name, last_name, reason)
        return None

    email = normalize_email(email)
    first_name = scrub_null_string(first_name) or first_name
    last_name = scrub_null_string(last_name) or last_name

    person_id = str(uuid.uuid4())
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """
                INSERT INTO crm_people (id, first_name, last_name, email, phone, tenant_id)
                VALUES (%s, %s, %s, %s, %s, %s)
            """,
                (person_id, first_name, last_name, email, phone, tenant_id),
            )
            conn.commit()
            _safe_audit(
                "create",
                "person",
                person_id,
                details={
                    "first_name": first_name,
                    "last_name": last_name,
                    "email": email,
                    "phone": phone,
                    "tenant_id": tenant_id,
                },
            )
            _keep_memory_link(tenant_id, "person", person_id)
            return person_id
        except Exception as e:
            conn.rollback()
            logger.error("Failed to create person: %s", e)
            return None


def get_person(
    person_id: str,
    tenant_id: str = DEFAULT_TENANT,
    *,
    scope: DataScope | None = None,
) -> dict[str, Any] | None:
    """Get a person by ID, with company JOIN.

    ``scope``: own-row-only when restricted (see ``search_people``) — a
    restricted caller requesting someone else's row gets ``None`` (same
    shape as "not found"), not an error that would confirm the id exists.
    """
    own_row_clause = ""
    params: tuple[Any, ...] = (person_id, tenant_id)
    if scope is not None and scope.restricted:
        own_row_clause = " AND p.id = %s"
        params = (*params, scope.person_id)
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            f"""
            SELECT p.*, c.id AS company_id, c.name AS company_name
            FROM crm_people p
            LEFT JOIN crm_companies c ON c.id = p.company_id AND c.tenant_id = p.tenant_id
            WHERE p.id = %s AND p.deleted_at IS NULL AND p.tenant_id = %s{own_row_clause}
        """,
            params,
        )
        row = cur.fetchone()
        return person_to_dict(row) if row else None


#: Columns an edit clears by sending "": stored as NULL, never as an empty string.
_CLEARED_TO_NULL = frozenset(
    {"email", "phone", "linkedin_url", "company_id", "domain_name", "employees"}
)


def _column_value(column: str, value: Any) -> Any:
    return None if value == "" and column in _CLEARED_TO_NULL else value


def _unchanged_since(expected_rev: int | None) -> tuple[str, list[Any]]:
    """A WHERE clause that lets an update through only while the row is still the
    one the caller read: ``expected_rev`` is its ``updated_at`` in microseconds
    (``robothor.views.sources.micros``). Nothing to add when it is None."""
    if expected_rev is None:
        return "", []
    return " AND (extract(epoch FROM updated_at) * 1000000)::bigint = %s", [expected_rev]


def update_person(
    person_id: str,
    tenant_id: str = DEFAULT_TENANT,
    *,
    expected_updated_at: datetime | None = None,
    expected_rev: int | None = None,
    **fields: Any,
) -> bool:
    """Update a person's fields. Only sets non-None fields; ``""`` clears one.

    With ``expected_updated_at`` (the ``updatedAt`` the editor was looking at)
    the write happens only if the row has not changed since; the check and the
    write are one statement, so two editors cannot both win. ``expected_rev``
    is the same check on the record's revision, as a view reads it.
    """
    for key in ("job_title", "city", "first_name", "last_name"):
        if key in fields and fields[key] is not None:
            fields[key] = scrub_null_string(fields[key])

    col_map = {
        "job_title": "job_title",
        "company_id": "company_id",
        "city": "city",
        "linkedin_url": "linkedin_url",
        "phone": "phone",
        "avatar_url": "avatar_url",
        "first_name": "first_name",
        "last_name": "last_name",
        "email": "email",
        # Outreach opt-out (migration 113). Booleans go through the same
        # "skip only None" filter as every other field, so passing False
        # clears the flag rather than being dropped as falsy.
        "do_not_contact": "do_not_contact",
    }
    sets: list[str] = []
    vals: list[Any] = []
    for key, col in col_map.items():
        if key in fields and fields[key] is not None:
            sets.append(f"{col} = %s")
            vals.append(_column_value(col, fields[key]))

    for jsonb_field in ("additional_emails", "additional_phones"):
        if jsonb_field in fields and fields[jsonb_field] is not None:
            sets.append(f"{jsonb_field} = %s::jsonb")
            vals.append(json.dumps(fields[jsonb_field]))

    if not sets:
        return False

    sets.append("updated_at = NOW()")
    vals.extend([person_id, tenant_id])
    unchanged, rev = _unchanged_since(expected_rev)
    vals.extend(rev)
    if expected_updated_at is not None:
        unchanged += " AND updated_at = %s"
        vals.append(expected_updated_at)

    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                f"UPDATE crm_people SET {', '.join(sets)} WHERE id = %s "
                f"AND deleted_at IS NULL AND tenant_id = %s{unchanged}",
                vals,
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            if ok:
                _safe_audit("update", "person", person_id, details={"fields": list(fields.keys())})
                _keep_memory_link(tenant_id, "person", person_id)
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to update person %s: %s", sanitize_log(person_id), e)
            return False


def delete_person(person_id: str, tenant_id: str = DEFAULT_TENANT) -> bool:
    """Soft-delete a person."""
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE crm_people SET deleted_at = NOW(), updated_at = NOW() "
                "WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s",
                (person_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            if ok:
                _safe_audit("delete", "person", person_id)
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to delete person %s: %s", sanitize_log(person_id), e)
            return False


def _same_record(keeper_id: str, loser_id: str) -> bool:
    """Whether two ids name one record. A merge of a record into itself would
    fold its own links into themselves and delete them."""
    try:
        return uuid.UUID(str(keeper_id)) == uuid.UUID(str(loser_id))
    except (TypeError, ValueError):
        return str(keeper_id) == str(loser_id)


def _lock_merge_pair(
    cur: Any, table: str, keeper_id: str, loser_id: str, tenant_id: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Read and row-lock a merge's keeper and loser, in id order.

    The locks make a concurrent affiliation write or outside-id upsert on
    either row wait for the merge (or the merge wait for it); id order keeps
    two merges of the same pair from deadlocking. ``FOR NO KEY UPDATE`` is
    what the merge's own updates take (it never changes a key), so a foreign
    key check on either row, such as a person moving to the keeper, still
    goes through while the merge holds it.
    """
    rows: dict[str, dict[str, Any] | None] = {}
    for row_id in sorted((str(keeper_id), str(loser_id))):
        cur.execute(
            f"SELECT * FROM {table} WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s "  # noqa: S608 - constant table
            "FOR NO KEY UPDATE",
            (row_id, tenant_id),
        )
        rows[row_id] = cur.fetchone()
    return rows[str(keeper_id)], rows[str(loser_id)]


def merge_people(
    keeper_id: str, loser_id: str, tenant_id: str = DEFAULT_TENANT
) -> dict[str, Any] | None:
    """Merge loser into keeper in a single transaction.

    1. Fill keeper's empty fields from loser
    2. Collect loser's emails/phones into keeper's additional_emails/phones
    3. Re-point contact_identifiers, conversations, notes, tasks; fold the
       loser's affiliations into the keeper's (duplicates de-duplicated)
    4. Soft-delete loser
    5. Create merge note on keeper
    """
    if _same_record(keeper_id, loser_id):
        logger.error("merge_people: keeper and loser are the same record")
        return None
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            keeper, loser = _lock_merge_pair(cur, "crm_people", keeper_id, loser_id, tenant_id)

            if not keeper or not loser:
                logger.error("merge_people: keeper or loser not found")
                return None

            # 1. Fill empty fields
            fillable = [
                "first_name",
                "last_name",
                "email",
                "phone",
                "job_title",
                "city",
                "linkedin_url",
                "avatar_url",
                "company_id",
            ]
            updates: list[str] = []
            update_vals: list[Any] = []
            for field in fillable:
                keeper_val = keeper.get(field)
                loser_val = loser.get(field)
                keeper_empty = not keeper_val or (
                    isinstance(keeper_val, str) and not keeper_val.strip()
                )
                loser_has = loser_val and (not isinstance(loser_val, str) or loser_val.strip())
                if keeper_empty and loser_has:
                    updates.append(f"{field} = %s")
                    update_vals.append(loser_val)

            # 2. Collect emails/phones
            existing_emails: list[str] = keeper.get("additional_emails") or []
            existing_phones: list[str] = keeper.get("additional_phones") or []

            loser_email = loser.get("email")
            keeper_email = keeper.get("email")
            if loser_email and loser_email != keeper_email and loser_email not in existing_emails:
                existing_emails.append(loser_email)
            for e in loser.get("additional_emails") or []:
                if e and e != keeper_email and e not in existing_emails:
                    existing_emails.append(e)

            loser_phone = loser.get("phone")
            keeper_phone = keeper.get("phone")
            if loser_phone and loser_phone != keeper_phone and loser_phone not in existing_phones:
                existing_phones.append(loser_phone)
            for p in loser.get("additional_phones") or []:
                if p and p != keeper_phone and p not in existing_phones:
                    existing_phones.append(p)

            if existing_emails:
                updates.append("additional_emails = %s::jsonb")
                update_vals.append(json.dumps(existing_emails))
            if existing_phones:
                updates.append("additional_phones = %s::jsonb")
                update_vals.append(json.dumps(existing_phones))

            if updates:
                updates.append("updated_at = NOW()")
                update_vals.append(keeper_id)
                cur.execute(
                    f"UPDATE crm_people SET {', '.join(updates)} WHERE id = %s",
                    update_vals,
                )

            # 3. Re-point related records
            cur.execute(
                "UPDATE contact_identifiers SET person_id = %s WHERE person_id = %s",
                (keeper_id, loser_id),
            )
            cur.execute(
                "UPDATE crm_conversations SET person_id = %s WHERE person_id = %s",
                (keeper_id, loser_id),
            )
            _fold_affiliations(cur, tenant_id, "person_id", keeper_id, loser_id)
            cur.execute(
                "UPDATE crm_notes SET person_id = %s WHERE person_id = %s AND deleted_at IS NULL",
                (keeper_id, loser_id),
            )
            cur.execute(
                "UPDATE crm_tasks SET person_id = %s WHERE person_id = %s AND deleted_at IS NULL",
                (keeper_id, loser_id),
            )

            # 4. Soft-delete loser
            cur.execute(
                "UPDATE crm_people SET deleted_at = NOW(), updated_at = NOW() WHERE id = %s",
                (loser_id,),
            )

            # 5. Create merge note
            loser_name = f"{loser.get('first_name', '')} {loser.get('last_name', '')}".strip()
            note_id = str(uuid.uuid4())
            cur.execute(
                "INSERT INTO crm_notes (id, title, body, person_id, tenant_id) VALUES (%s, %s, %s, %s, %s)",
                (
                    note_id,
                    "Duplicate Merged",
                    f"Merged duplicate: {loser_name} (id: {loser_id})",
                    keeper_id,
                    tenant_id,
                ),
            )

            conn.commit()
            _safe_audit(
                "merge",
                "person",
                keeper_id,
                details={"loser_id": loser_id, "loser_name": loser_name},
            )
            _record_memory_merge(tenant_id, "person", keeper_id, loser_id)
            return get_person(keeper_id, tenant_id)

        except Exception as e:
            conn.rollback()
            logger.error("Failed to merge person %s into %s: %s", loser_id, keeper_id, e)
            return None


def merge_companies(
    keeper_id: str, loser_id: str, tenant_id: str = DEFAULT_TENANT
) -> dict[str, Any] | None:
    """Merge loser company into keeper.

    1. Fill keeper's empty fields from loser
    2. Re-point crm_people.company_id, crm_notes.company_id, the loser's
       outside-system identifiers and affiliations (duplicates folded), and
       re-parent its children onto the keeper without making a loop
    3. Soft-delete loser
    """
    if _same_record(keeper_id, loser_id):
        logger.error("merge_companies: keeper and loser are the same record")
        return None
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            _lock_hierarchy(cur, tenant_id)
            keeper, loser = _lock_merge_pair(cur, "crm_companies", keeper_id, loser_id, tenant_id)
            # Every company the merge writes is locked before any person, the
            # order an affiliation write takes them in (company, then person).
            cur.execute(
                "SELECT id FROM crm_companies WHERE parent_company_id = %s AND tenant_id = %s "
                "ORDER BY id FOR NO KEY UPDATE",
                (loser_id, tenant_id),
            )

            if not keeper or not loser:
                logger.error("merge_companies: keeper or loser not found")
                return None

            fillable = [
                "domain_name",
                "employees",
                "address_street1",
                "address_street2",
                "address_city",
                "address_state",
                "address_postcode",
                "address_country",
                "linkedin_url",
            ]
            updates: list[str] = []
            update_vals: list[Any] = []
            for field in fillable:
                keeper_val = keeper.get(field)
                loser_val = loser.get(field)
                keeper_empty = not keeper_val or (
                    isinstance(keeper_val, str) and not keeper_val.strip()
                )
                loser_has = loser_val and (not isinstance(loser_val, str) or loser_val.strip())
                if keeper_empty and loser_has:
                    updates.append(f"{field} = %s")
                    update_vals.append(loser_val)

            if updates:
                updates.append("updated_at = NOW()")
                update_vals.append(keeper_id)
                cur.execute(
                    f"UPDATE crm_companies SET {', '.join(updates)} WHERE id = %s",
                    update_vals,
                )

            cur.execute(
                "UPDATE crm_people SET company_id = %s WHERE company_id = %s AND deleted_at IS NULL",
                (keeper_id, loser_id),
            )
            cur.execute(
                "UPDATE crm_notes SET company_id = %s WHERE company_id = %s AND deleted_at IS NULL",
                (keeper_id, loser_id),
            )
            cur.execute(
                "UPDATE crm_company_identifiers SET company_id = %s, updated_at = NOW() "
                "WHERE tenant_id = %s AND company_id = %s",
                (keeper_id, tenant_id, loser_id),
            )
            _fold_affiliations(cur, tenant_id, "company_id", keeper_id, loser_id)
            loser_parent = loser.get("parent_company_id")
            _merge_company_hierarchy(
                cur, tenant_id, keeper_id, loser_id, str(loser_parent) if loser_parent else None
            )
            cur.execute(
                "UPDATE crm_companies SET deleted_at = NOW(), updated_at = NOW() WHERE id = %s",
                (loser_id,),
            )

            conn.commit()
            _safe_audit(
                "merge",
                "company",
                keeper_id,
                details={"loser_id": loser_id, "loser_name": loser.get("name", "")},
            )
            _record_memory_merge(tenant_id, "company", keeper_id, loser_id)
            return get_company(keeper_id, tenant_id)

        except Exception as e:
            conn.rollback()
            logger.error("Failed to merge company %s into %s: %s", loser_id, keeper_id, e)
            return None


def list_people(
    search: str | None = None,
    limit: int = 20,
    tenant_id: str = DEFAULT_TENANT,
    *,
    scope: DataScope | None = None,
) -> list[dict[str, Any]]:
    """List people, optionally filtered by search term.

    When ``search`` is a name that matches the operator, the operator's row
    is sorted first so agent-facing tools like ``list_people("<first-name>")``
    resolve to the operator before other contacts sharing the name.

    ``scope``: own-row-only when restricted — see ``search_people``. A
    restricted caller's unfiltered listing (no ``search``) returns at most
    their own row.
    """
    if search:
        return search_people(search, tenant_id, prefer_owner=True, scope=scope)
    own_row_clause = ""
    params: tuple[Any, ...] = (tenant_id,)
    if scope is not None and scope.restricted:
        own_row_clause = " AND p.id = %s"
        params = (*params, scope.person_id)
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            f"""
            SELECT p.*, c.name AS company_name
            FROM crm_people p
            LEFT JOIN crm_companies c ON c.id = p.company_id
            WHERE p.deleted_at IS NULL AND p.tenant_id = %s{own_row_clause}
            ORDER BY p.updated_at DESC LIMIT %s
        """,
            (*params, limit),
        )
        return [person_to_dict(r) for r in cur.fetchall()]


def do_not_contact_emails(
    emails: Iterable[str | None],
    tenant_id: str = DEFAULT_TENANT,
) -> set[str]:
    """Return the subset of ``emails`` that belongs to an opted-out person.

    The read side of ``crm_people.do_not_contact`` (migration 113). Outbound
    email paths call this with every recipient of a message and refuse the
    send if the result is non-empty; see
    ``robothor.engine.tools.handlers.gws``.

    An address reaches a person three ways, and all three are checked —
    honouring the opt-out on the primary address only would leave the exact
    hole the flag exists to close:

    * ``crm_people.email`` — the primary address,
    * ``crm_people.additional_emails`` — the JSONB list of secondaries,
    * ``contact_identifiers`` rows on the ``email`` channel — how inbound
      mail actually resolves to a person.

    Comparison is case-insensitive and the returned addresses are lowercased,
    so a caller matching them back against its own recipient list must
    lowercase too. Soft-deleted people are ignored: a deleted row is not a
    live opt-out, and ``crm_people`` rows are never hard-deleted.

    Raises whatever the database raises. This is deliberate — the caller
    treats a failed lookup as a refusal, because "we could not check the
    opt-out list" is not the same as "nobody opted out".
    """
    wanted = sorted({e.strip().lower() for e in emails if e and e.strip()})
    if not wanted:
        return set()

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT LOWER(p.email) AS addr
              FROM crm_people p
             WHERE p.tenant_id = %s AND p.deleted_at IS NULL AND p.do_not_contact
               AND LOWER(p.email) = ANY(%s)
            UNION
            SELECT LOWER(ae.value #>> '{}') AS addr
              FROM crm_people p
              CROSS JOIN LATERAL jsonb_array_elements(
                  CASE WHEN jsonb_typeof(p.additional_emails) = 'array'
                       THEN p.additional_emails ELSE '[]'::jsonb END) AS ae(value)
             WHERE p.tenant_id = %s AND p.deleted_at IS NULL AND p.do_not_contact
               AND LOWER(ae.value #>> '{}') = ANY(%s)
            UNION
            SELECT LOWER(ci.identifier) AS addr
              FROM contact_identifiers ci
              JOIN crm_people p ON p.id = ci.person_id
             WHERE ci.tenant_id = %s AND ci.channel = 'email'
               AND p.tenant_id = %s AND p.deleted_at IS NULL AND p.do_not_contact
               AND LOWER(ci.identifier) = ANY(%s)
            """,
            (tenant_id, wanted, tenant_id, wanted, tenant_id, tenant_id, wanted),
        )
        return {row["addr"] for row in cur.fetchall() if row["addr"]}


#: How many trailing digits identify a phone number for the opt-out check:
#: a ten-digit national number, whatever country code or punctuation was
#: written around it.
_PHONE_MATCH_DIGITS = 10


def _phone_match_key(phone: str | None) -> str | None:
    """The last ten digits of ``phone``, or ``None`` when it has fewer."""
    if not phone:
        return None
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) < _PHONE_MATCH_DIGITS:
        return None
    return digits[-_PHONE_MATCH_DIGITS:]


def do_not_contact_phones(
    phones: Iterable[str | None],
    tenant_id: str = DEFAULT_TENANT,
) -> set[str]:
    """Return the subset of ``phones`` that belongs to an opted-out person.

    The phone half of :func:`do_not_contact_emails`: an SMS or voice sender
    calls this with every number it is about to contact and refuses the send
    if the result is non-empty.

    Numbers are written every way a person writes them -- ``+1 (555) 123-4567``,
    dotted, dashed or bare digits -- so both sides are compared on
    their last ten digits, digits only. A number with fewer than ten digits
    matches nothing. The match assumes NANP (US/Canada) numbers; an
    international deployment must normalise both sides to E.164 before
    calling (nine-digit national numbers never match). The returned strings
    are the caller's own, exactly as passed, so it can drop them from its
    recipient list without normalising.

    A number reaches a person three ways, and all three are checked, for the
    reason :func:`do_not_contact_emails` gives: ``crm_people.phone``,
    the ``crm_people.additional_phones`` JSONB list, and ``contact_identifiers``
    rows on the ``sms`` and ``voice`` channels. Soft-deleted people are
    ignored.

    Raises whatever the database raises: a failed lookup is a refusal, not a
    clean bill.
    """
    by_key: dict[str, set[str]] = {}
    for phone in phones:
        key = _phone_match_key(phone.strip() if phone else None)
        if key is not None and phone is not None:
            by_key.setdefault(key, set()).add(phone)
    if not by_key:
        return set()
    wanted = sorted(by_key)

    # Stored numbers are normalised in SQL the same way: strip non-digits,
    # keep the last ten, and ignore anything shorter.
    def matches(col: str) -> str:
        digits = f"regexp_replace({col}, '[^0-9]', '', 'g')"
        return f"length({digits}) >= 10 AND RIGHT({digits}, 10) = ANY(%s)"

    def key_of(col: str) -> str:
        return f"RIGHT(regexp_replace({col}, '[^0-9]', '', 'g'), 10)"

    extra = "(ap.value #>> '{}')"
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            f"""
            SELECT {key_of("p.phone")} AS digits
              FROM crm_people p
             WHERE p.tenant_id = %s AND p.deleted_at IS NULL AND p.do_not_contact
               AND {matches("p.phone")}
            UNION
            SELECT {key_of(extra)} AS digits
              FROM crm_people p
              CROSS JOIN LATERAL jsonb_array_elements(
                  CASE WHEN jsonb_typeof(p.additional_phones) = 'array'
                       THEN p.additional_phones ELSE '[]'::jsonb END) AS ap(value)
             WHERE p.tenant_id = %s AND p.deleted_at IS NULL AND p.do_not_contact
               AND {matches(extra)}
            UNION
            SELECT {key_of("ci.identifier")} AS digits
              FROM contact_identifiers ci
              JOIN crm_people p ON p.id = ci.person_id
             WHERE ci.tenant_id = %s AND ci.channel IN ('sms', 'voice')
               AND p.tenant_id = %s AND p.deleted_at IS NULL AND p.do_not_contact
               AND {matches("ci.identifier")}
            """,
            (tenant_id, wanted, tenant_id, wanted, tenant_id, tenant_id, wanted),
        )
        blocked = {row["digits"] for row in cur.fetchall() if row["digits"]}
    return {phone for key in blocked for phone in by_key.get(key, ())}


# ─── Companies ───────────────────────────────────────────────────────────


def find_or_create_company(name: str, tenant_id: str = DEFAULT_TENANT) -> str | None:
    """Find a company by name (ILIKE), or create it. Returns company UUID."""
    if name.strip().lower() in COMPANY_BLOCKLIST:
        logger.info("Blocked find_or_create_company(%s): in blocklist", name)
        return None

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT id FROM crm_companies WHERE name ILIKE %s AND deleted_at IS NULL AND tenant_id = %s LIMIT 1",
            (f"%{name}%", tenant_id),
        )
        row = cur.fetchone()
        if row:
            result: str = str(row["id"])
            return result

        company_id = str(uuid.uuid4())
        try:
            cur.execute(
                "INSERT INTO crm_companies (id, name, tenant_id) VALUES (%s, %s, %s)",
                (company_id, name, tenant_id),
            )
            conn.commit()
            _safe_audit(
                "create", "company", company_id, details={"name": name, "via": "find_or_create"}
            )
            _keep_memory_link(tenant_id, "company", company_id)
            return company_id
        except Exception as e:
            conn.rollback()
            logger.error("Failed to create company: %s", e)
            return None


def create_company(
    name: str,
    domain_name: str | None = None,
    employees: int | None = None,
    address_street1: str | None = None,
    address_street2: str | None = None,
    address_city: str | None = None,
    address_state: str | None = None,
    address_postcode: str | None = None,
    address_country: str | None = None,
    address: str | None = None,
    linkedin_url: str | None = None,
    ideal_customer_profile: bool = False,
    tenant_id: str = DEFAULT_TENANT,
) -> str | None:
    """Create a company. Returns company UUID."""
    # Flat address fallback: map to address_street1 if structured not provided
    if address and not address_street1:
        address_street1 = address

    company_id = str(uuid.uuid4())
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """
                INSERT INTO crm_companies (id, name, domain_name, employees,
                    address_street1, address_street2, address_city, address_state,
                    address_postcode, address_country,
                    linkedin_url, ideal_customer_profile, tenant_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
                (
                    company_id,
                    name,
                    domain_name,
                    employees,
                    address_street1,
                    address_street2,
                    address_city,
                    address_state,
                    address_postcode,
                    address_country,
                    linkedin_url,
                    ideal_customer_profile,
                    tenant_id,
                ),
            )
            conn.commit()
            _safe_audit("create", "company", company_id, details={"name": name})
            _keep_memory_link(tenant_id, "company", company_id)
            return company_id
        except Exception as e:
            conn.rollback()
            logger.error("Failed to create company: %s", e)
            return None


def get_company(company_id: str, tenant_id: str = DEFAULT_TENANT) -> dict[str, Any] | None:
    """Get a company by ID."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT * FROM crm_companies WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s",
            (company_id, tenant_id),
        )
        row = cur.fetchone()
        return company_to_dict(row) if row else None


def update_company(
    company_id: str,
    tenant_id: str = DEFAULT_TENANT,
    *,
    expected_updated_at: datetime | None = None,
    expected_rev: int | None = None,
    **fields: Any,
) -> bool:
    """Update a company's fields; see :func:`update_person` for ``""`` and
    ``expected_updated_at`` and ``expected_rev``."""
    col_map = {
        "domain_name": "domain_name",
        "employees": "employees",
        "address_street1": "address_street1",
        "address_street2": "address_street2",
        "address_city": "address_city",
        "address_state": "address_state",
        "address_postcode": "address_postcode",
        "address_country": "address_country",
        "address": "address_street1",  # flat fallback
        "linkedin_url": "linkedin_url",
        "ideal_customer_profile": "ideal_customer_profile",
        "name": "name",
    }
    sets: list[str] = []
    vals: list[Any] = []
    for key, col in col_map.items():
        if key in fields and fields[key] is not None:
            sets.append(f"{col} = %s")
            vals.append(_column_value(col, fields[key]))

    if not sets:
        return False

    sets.append("updated_at = NOW()")
    vals.extend([company_id, tenant_id])
    unchanged, rev = _unchanged_since(expected_rev)
    vals.extend(rev)
    if expected_updated_at is not None:
        unchanged += " AND updated_at = %s"
        vals.append(expected_updated_at)

    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                f"UPDATE crm_companies SET {', '.join(sets)} WHERE id = %s "
                f"AND deleted_at IS NULL AND tenant_id = %s{unchanged}",
                vals,
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            if ok:
                _safe_audit(
                    "update", "company", company_id, details={"fields": list(fields.keys())}
                )
                _keep_memory_link(tenant_id, "company", company_id)
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to update company %s: %s", sanitize_log(company_id), e)
            return False


def delete_company(company_id: str, tenant_id: str = DEFAULT_TENANT) -> bool:
    """Soft-delete a company.

    Its children move to the top level, as a hard delete does (``ON DELETE SET
    NULL``), so no live company points at a deleted parent.
    """
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            _lock_hierarchy(cur, tenant_id)
            cur.execute(
                "UPDATE crm_companies SET deleted_at = NOW(), updated_at = NOW() "
                "WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s",
                (company_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            if ok:
                cur.execute(
                    "UPDATE crm_companies SET parent_company_id = NULL, updated_at = NOW() "
                    "WHERE parent_company_id = %s AND tenant_id = %s",
                    (company_id, tenant_id),
                )
            conn.commit()
            if ok:
                _safe_audit("delete", "company", company_id)
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to delete company %s: %s", sanitize_log(company_id), e)
            return False


def list_companies(
    search: str | None = None, limit: int = 50, tenant_id: str = DEFAULT_TENANT
) -> list[dict[str, Any]]:
    """List companies, optionally filtered by name search."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        if search:
            cur.execute(
                """
                SELECT * FROM crm_companies
                WHERE deleted_at IS NULL AND tenant_id = %s AND name ILIKE %s
                ORDER BY updated_at DESC LIMIT %s
            """,
                (tenant_id, f"%{search}%", limit),
            )
        else:
            cur.execute(
                """
                SELECT * FROM crm_companies
                WHERE deleted_at IS NULL AND tenant_id = %s
                ORDER BY updated_at DESC LIMIT %s
            """,
                (tenant_id, limit),
            )
        return [company_to_dict(r) for r in cur.fetchall()]


# ─── Hierarchy, external identifiers, affiliations ──────────────────────
#
# A plugin that syncs an organization chart from an outside system keys every
# row by that system's id (``system`` + ``identifier``), never by name: a
# renamed company stays one row, two companies that share a name stay two.
# Companies map through ``crm_company_identifiers``; people reuse
# ``contact_identifiers`` with ``channel`` = the system name.
#
# Upserts are idempotent (a repeat with the same values writes nothing) and
# safe under concurrent calls: the unique keys decide the race and the loser
# re-reads the winner's row. A soft-deleted row found by its identifier is
# never revived silently: the upsert leaves it as it is and reports
# ``deleted: True``; pass ``restore=True`` to undelete and update it.
#
# Invalid input raises ``ValueError`` (unknown field, blank key, a parent or
# person in another tenant, a hierarchy loop); database errors propagate after
# the rollback. These are sync primitives: a silent ``None`` would hide a bad
# record among hundreds.

#: Company columns an upsert may set besides ``name`` and ``parent_company_id``.
COMPANY_UPSERT_FIELDS = frozenset(
    {
        "domain_name",
        "employees",
        "address_street1",
        "address_street2",
        "address_city",
        "address_state",
        "address_postcode",
        "address_country",
        "linkedin_url",
        "ideal_customer_profile",
    }
)

#: Person columns an upsert may set besides name, email and phone. Opt-outs
#: (``do_not_contact``) are deliberately absent: a sync must not clear one.
PERSON_UPSERT_FIELDS = frozenset({"job_title", "city", "linkedin_url", "avatar_url", "company_id"})

_MAX_HIERARCHY_DEPTH = 100


def _required_text(value: Any, what: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise ValueError(f"{what} is required")
    return text


def _normalize_role(role: Any) -> str:
    return _required_text(role, "role").lower()


def _check_fields(
    fields: dict[str, Any] | None, allowed: frozenset[str], what: str
) -> dict[str, Any]:
    fields = dict(fields or {})
    unknown = sorted(set(fields) - allowed)
    if unknown:
        raise ValueError(
            f"unknown {what} field(s): {', '.join(unknown)}; allowed: {', '.join(sorted(allowed))}"
        )
    return fields


def _differs(current: Any, wanted: Any) -> bool:
    if current is None or wanted is None:
        return (current is None) != (wanted is None)
    if isinstance(current, bool) or isinstance(wanted, bool):
        return bool(current) != bool(wanted)
    return str(current) != str(wanted)


def _require_row(
    cur: Any, table: str, row_id: str, tenant_id: str, what: str, *, share: bool = False
) -> None:
    """Refuse an id that is not a live row of this tenant (``ValueError``).

    ``share`` keeps the row share-locked until the transaction ends, so a
    merge cannot move the row's links and delete it in between.
    """
    try:
        uuid.UUID(str(row_id))
    except (TypeError, ValueError):
        raise ValueError(f"{what} id {row_id!r} is not a valid id") from None
    lock = " FOR SHARE" if share else ""
    cur.execute(
        f"SELECT 1 FROM {table} WHERE id = %s AND tenant_id = %s AND deleted_at IS NULL{lock}",  # noqa: S608 - constant table
        (str(row_id), tenant_id),
    )
    if cur.fetchone() is None:
        raise ValueError(f"{what} {row_id} not found")


def _as_value_error(exc: Exception) -> ValueError:
    diag = getattr(exc, "diag", None)
    message = getattr(diag, "message_primary", None) or str(exc).splitlines()[0]
    return ValueError(message)


def _lock_hierarchy(cur: Any, tenant_id: str) -> None:
    """Take the tenant's company-hierarchy lock for this transaction.

    The parent guard trigger takes the same lock, but only once its UPDATE
    has locked the row. Every write that changes the hierarchy calls this
    first, before locking any company row, so all of them take the two locks
    in one order and cannot deadlock against each other.
    """
    cur.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"crm_company_hierarchy:{tenant_id or ''}",),
    )


def _lock_mapped_row(
    cur: Any, table: str, owner_sql: str, owner_params: tuple[Any, ...], row_id: str, tenant_id: str
) -> tuple[dict[str, Any] | None, str]:
    """Lock the row an outside id maps to, following the id if it moves.

    A merge may move the outside id to its keeper while this waits for the
    row. After the lock, the mapping is read again; if it now names another
    row, that row is locked instead. Returns ``(row, row_id)``.
    """
    for _attempt in range(3):
        cur.execute(
            f"SELECT * FROM {table} WHERE id = %s AND tenant_id = %s FOR UPDATE",  # noqa: S608 - constant table
            (row_id, tenant_id),
        )
        row = cur.fetchone()
        cur.execute(owner_sql, owner_params)
        mapped = cur.fetchone()
        owner = str(mapped["owner"]) if mapped and mapped["owner"] else None
        if owner is None or owner == row_id:
            return row, row_id
        row_id = owner
    raise RuntimeError("the outside id kept moving between records; retry the write")


def _ancestor_ids(cur: Any, company_id: str) -> list[str]:
    """Ids above ``company_id``, nearest first (deleted ones included)."""
    cur.execute(
        """
        WITH RECURSIVE up(id, parent, depth) AS (
            SELECT id, parent_company_id, 0 FROM crm_companies WHERE id = %s
            UNION ALL
            SELECT c.id, c.parent_company_id, up.depth + 1
            FROM crm_companies c JOIN up ON c.id = up.parent
            WHERE up.depth < %s
        )
        SELECT id FROM up WHERE depth > 0 ORDER BY depth
        """,
        (company_id, _MAX_HIERARCHY_DEPTH),
    )
    return [str(r["id"] if isinstance(r, dict) else r[0]) for r in cur.fetchall()]


def upsert_company_by_identifier(
    system: str,
    identifier: str,
    *,
    name: str,
    parent_company_id: str | None = None,
    fields: dict[str, Any] | None = None,
    restore: bool = False,
    update_existing: bool = True,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any]:
    """Create or update the company an outside system knows as ``identifier``.

    Returns ``{"id", "created", "updated", "deleted"}``. ``parent_company_id``
    of ``None`` leaves an existing parent as it is (``set_company_parent``
    clears one); ``fields`` takes the columns in ``COMPANY_UPSERT_FIELDS``.
    ``update_existing=False`` makes it a find-or-create: a company the id
    already maps to is returned as it is, and ``restore`` is ignored.
    """
    system = _required_text(system, "system")
    identifier = _required_text(identifier, "identifier")
    name = _required_text(name, "name")
    fields = _check_fields(fields, COMPANY_UPSERT_FIELDS, "company")

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        # Checks first, outside the write: a refusal leaves nothing to roll back.
        if parent_company_id is not None:
            # The lock first, so a concurrent delete cannot remove the parent
            # between the check and the write.
            _lock_hierarchy(cur, tenant_id)
            _require_row(cur, "crm_companies", parent_company_id, tenant_id, "parent company")
        try:
            company_id: str | None = None
            for _attempt in range(3):
                cur.execute(
                    "SELECT company_id FROM crm_company_identifiers "
                    "WHERE tenant_id = %s AND system = %s AND identifier = %s",
                    (tenant_id, system, identifier),
                )
                found = cur.fetchone()
                if found:
                    company_id = str(found["company_id"])
                    break
                new_id = str(uuid.uuid4())
                columns = {
                    "id": new_id,
                    "name": name,
                    "tenant_id": tenant_id,
                    "parent_company_id": parent_company_id,
                    **fields,
                }
                cur.execute("SAVEPOINT crm_upsert_company")
                cur.execute(
                    f"INSERT INTO crm_companies ({', '.join(columns)}) "  # noqa: S608 - allowlisted columns
                    f"VALUES ({', '.join(['%s'] * len(columns))})",
                    list(columns.values()),
                )
                cur.execute(
                    "INSERT INTO crm_company_identifiers (tenant_id, system, identifier, company_id) "
                    "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING company_id",
                    (tenant_id, system, identifier, new_id),
                )
                if cur.fetchone():
                    cur.execute("RELEASE SAVEPOINT crm_upsert_company")
                    conn.commit()
                    _safe_audit(
                        "create",
                        "company",
                        new_id,
                        tenant_id=tenant_id,
                        details={
                            "name": name,
                            "via": "upsert_by_identifier",
                            "system": system,
                            "tenant_id": tenant_id,
                        },
                    )
                    _keep_memory_link(tenant_id, "company", new_id)
                    return {"id": new_id, "created": True, "updated": False, "deleted": False}
                # Another writer claimed the identifier first: drop our row, read theirs.
                cur.execute("ROLLBACK TO SAVEPOINT crm_upsert_company")
            if company_id is None:
                raise RuntimeError("could not settle the company identifier after 3 attempts")

            row, company_id = _lock_mapped_row(
                cur,
                "crm_companies",
                "SELECT company_id AS owner FROM crm_company_identifiers "
                "WHERE tenant_id = %s AND system = %s AND identifier = %s",
                (tenant_id, system, identifier),
                company_id,
                tenant_id,
            )
            if row is None:
                raise ValueError(f"identifier maps to company {company_id} outside this tenant")
            deleted = row["deleted_at"] is not None
            if not update_existing:
                conn.commit()
                return {"id": company_id, "created": False, "updated": False, "deleted": deleted}
            if deleted and not restore:
                conn.commit()
                return {"id": company_id, "created": False, "updated": False, "deleted": True}

            wanted: dict[str, Any] = {"name": name, **fields}
            if parent_company_id is not None:
                wanted["parent_company_id"] = parent_company_id
            changes = {k: v for k, v in wanted.items() if _differs(row.get(k), v)}
            if changes or deleted:
                sets = [f"{col} = %s" for col in changes]
                if deleted:
                    sets.append("deleted_at = NULL")
                sets.append("updated_at = NOW()")
                cur.execute(
                    f"UPDATE crm_companies SET {', '.join(sets)} WHERE id = %s",  # noqa: S608 - allowlisted columns
                    [*changes.values(), company_id],
                )
            conn.commit()
            if changes or deleted:
                _safe_audit(
                    "restore" if deleted else "update",
                    "company",
                    company_id,
                    tenant_id=tenant_id,
                    details={"fields": sorted(changes), "via": "upsert_by_identifier"},
                )
                _keep_memory_link(tenant_id, "company", company_id)
            return {
                "id": company_id,
                "created": False,
                "updated": bool(changes or deleted),
                "deleted": False,
            }
        except psycopg2.errors.CheckViolation as exc:
            conn.rollback()
            raise _as_value_error(exc) from exc
        except Exception:
            conn.rollback()
            raise


def upsert_person_by_identifier(
    system: str,
    identifier: str,
    *,
    first_name: str,
    last_name: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    fields: dict[str, Any] | None = None,
    restore: bool = False,
    update_existing: bool = True,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any]:
    """Create or update the person an outside system knows as ``identifier``.

    The mapping lives in ``contact_identifiers`` with ``channel`` = ``system``.
    Returns ``{"id", "created", "updated", "deleted"}``. ``None`` for
    ``last_name``, ``email`` or ``phone`` leaves the stored value as it is.
    ``update_existing=False`` makes it a find-or-create: a person the id
    already maps to is returned as it is, and ``restore`` is ignored.
    """
    system = _required_text(system, "system")
    identifier = _required_text(identifier, "identifier")
    first_name = scrub_null_string(_required_text(first_name, "first_name")) or ""
    if last_name is not None:
        last_name = scrub_null_string(last_name.strip()) or ""
    fields = _check_fields(fields, PERSON_UPSERT_FIELDS, "person")
    # Validate the address as given: normalizing first would turn a malformed
    # one into None, which reads as "leave the stored address as it is".
    valid, reason = validate_person_input(
        first_name, last_name or "", email.strip() if email else None
    )
    # A find-or-create checks the display fields only when it creates: a
    # retry for a person the id already maps to gets that person back.
    if not valid and update_existing:
        raise ValueError(reason)
    if email is not None:
        email = normalize_email(email)
    display = f"{first_name} {last_name or ''}".strip()

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        if fields.get("company_id"):
            _require_row(cur, "crm_companies", fields["company_id"], tenant_id, "company")
        try:
            key = (tenant_id, system, identifier)
            person_id: str | None = None
            for _attempt in range(3):
                cur.execute(
                    "SELECT person_id FROM contact_identifiers "
                    "WHERE tenant_id = %s AND channel = %s AND identifier = %s",
                    key,
                )
                found = cur.fetchone()
                if found and found["person_id"]:
                    person_id = str(found["person_id"])
                    break
                if not valid:
                    raise ValueError(reason)
                new_id = str(uuid.uuid4())
                columns = {
                    "id": new_id,
                    "first_name": first_name,
                    "last_name": last_name or "",
                    "email": email,
                    "phone": phone,
                    "tenant_id": tenant_id,
                    **fields,
                }
                cur.execute("SAVEPOINT crm_upsert_person")
                cur.execute(
                    f"INSERT INTO crm_people ({', '.join(columns)}) "  # noqa: S608 - allowlisted columns
                    f"VALUES ({', '.join(['%s'] * len(columns))})",
                    list(columns.values()),
                )
                if found:
                    # A row the resolver made with no person yet: claim it.
                    cur.execute(
                        "UPDATE contact_identifiers SET person_id = %s, "
                        "display_name = COALESCE(display_name, %s), updated_at = NOW() "
                        "WHERE tenant_id = %s AND channel = %s AND identifier = %s "
                        "AND person_id IS NULL RETURNING person_id",
                        (new_id, display, *key),
                    )
                else:
                    cur.execute(
                        "INSERT INTO contact_identifiers (tenant_id, channel, identifier, "
                        "display_name, person_id) VALUES (%s, %s, %s, %s, %s) "
                        "ON CONFLICT DO NOTHING RETURNING person_id",
                        (*key, display, new_id),
                    )
                if cur.fetchone():
                    cur.execute("RELEASE SAVEPOINT crm_upsert_person")
                    conn.commit()
                    _safe_audit(
                        "create",
                        "person",
                        new_id,
                        tenant_id=tenant_id,
                        details={
                            "via": "upsert_by_identifier",
                            "system": system,
                            "tenant_id": tenant_id,
                        },
                    )
                    _keep_memory_link(tenant_id, "person", new_id)
                    return {"id": new_id, "created": True, "updated": False, "deleted": False}
                cur.execute("ROLLBACK TO SAVEPOINT crm_upsert_person")
            if person_id is None:
                raise RuntimeError("could not settle the person identifier after 3 attempts")

            row, person_id = _lock_mapped_row(
                cur,
                "crm_people",
                "SELECT person_id AS owner FROM contact_identifiers "
                "WHERE tenant_id = %s AND channel = %s AND identifier = %s",
                key,
                person_id,
                tenant_id,
            )
            if row is None:
                raise ValueError(f"identifier maps to person {person_id} outside this tenant")
            deleted = row["deleted_at"] is not None
            if not update_existing:
                conn.commit()
                return {"id": person_id, "created": False, "updated": False, "deleted": deleted}
            if deleted and not restore:
                conn.commit()
                return {"id": person_id, "created": False, "updated": False, "deleted": True}

            optional = {"last_name": last_name, "email": email, "phone": phone}
            wanted: dict[str, Any] = {
                "first_name": first_name,
                **fields,
                **{col: value for col, value in optional.items() if value is not None},
            }
            changes = {k: v for k, v in wanted.items() if _differs(row.get(k), v)}
            if changes or deleted:
                sets = [f"{col} = %s" for col in changes]
                if deleted:
                    sets.append("deleted_at = NULL")
                sets.append("updated_at = NOW()")
                cur.execute(
                    f"UPDATE crm_people SET {', '.join(sets)} WHERE id = %s",  # noqa: S608 - allowlisted columns
                    [*changes.values(), person_id],
                )
            conn.commit()
            if changes or deleted:
                _safe_audit(
                    "restore" if deleted else "update",
                    "person",
                    person_id,
                    tenant_id=tenant_id,
                    details={"fields": sorted(changes), "via": "upsert_by_identifier"},
                )
                _keep_memory_link(tenant_id, "person", person_id)
            return {
                "id": person_id,
                "created": False,
                "updated": bool(changes or deleted),
                "deleted": False,
            }
        except psycopg2.errors.CheckViolation as exc:
            conn.rollback()
            raise _as_value_error(exc) from exc
        except Exception:
            conn.rollback()
            raise


def get_company_by_identifier(
    system: str, identifier: str, *, tenant_id: str = DEFAULT_TENANT
) -> dict[str, Any] | None:
    """The live company an outside system knows as ``identifier``, or ``None``."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT c.* FROM crm_company_identifiers ci
            JOIN crm_companies c ON c.id = ci.company_id
            WHERE ci.tenant_id = %s AND ci.system = %s AND ci.identifier = %s
              AND c.tenant_id = %s AND c.deleted_at IS NULL
            """,
            (tenant_id, (system or "").strip(), (identifier or "").strip(), tenant_id),
        )
        row = cur.fetchone()
        return company_to_dict(row) if row else None


def get_person_by_identifier(
    system: str, identifier: str, *, tenant_id: str = DEFAULT_TENANT
) -> dict[str, Any] | None:
    """The live person an outside system knows as ``identifier``, or ``None``."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT person_id FROM contact_identifiers "
            "WHERE tenant_id = %s AND channel = %s AND identifier = %s AND person_id IS NOT NULL",
            (tenant_id, (system or "").strip(), (identifier or "").strip()),
        )
        row = cur.fetchone()
    return get_person(str(row["person_id"]), tenant_id) if row else None


def resolve_person_by_identifier(
    system: str,
    identifier: str,
    *,
    first_name: str | None = None,
    last_name: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any]:
    """Find or create the person an outside system knows as ``identifier``.

    Matched by ``(system, identifier)`` alone, never by name or email, so two
    people who share a name stay two people. A person the id already maps to
    is returned unchanged; otherwise one is created with the display fields
    given (the identifier stands in for a missing first name). A mapped person
    that was soft-deleted comes back with ``deleted: true`` and ``person:
    None``; it is not restored.

    Returns ``{"id", "created", "deleted", "person"}``.
    """
    identifier = _required_text(identifier, "identifier")
    result = upsert_person_by_identifier(
        system,
        identifier,
        first_name=(first_name or "").strip() or identifier,
        last_name=last_name,
        email=email or None,
        phone=phone or None,
        update_existing=False,
        tenant_id=tenant_id,
    )
    person = None if result["deleted"] else get_person(result["id"], tenant_id)
    return {
        "id": result["id"],
        "created": result["created"],
        "deleted": result["deleted"],
        "person": person,
    }


def resolve_company_by_identifier(
    system: str,
    identifier: str,
    *,
    name: str | None = None,
    domain_name: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any]:
    """Find or create the company an outside system knows as ``identifier``.

    The company counterpart of :func:`resolve_person_by_identifier`: matched
    by ``(system, identifier)`` alone, an existing company returned unchanged,
    a new one named ``name`` (or the identifier). Returns
    ``{"id", "created", "deleted", "company"}``.
    """
    identifier = _required_text(identifier, "identifier")
    result = upsert_company_by_identifier(
        system,
        identifier,
        name=(name or "").strip() or identifier,
        fields={"domain_name": domain_name} if domain_name else None,
        update_existing=False,
        tenant_id=tenant_id,
    )
    company = None if result["deleted"] else get_company(result["id"], tenant_id)
    return {
        "id": result["id"],
        "created": result["created"],
        "deleted": result["deleted"],
        "company": company,
    }


def list_company_identifiers(
    company_id: str, *, tenant_id: str = DEFAULT_TENANT
) -> list[dict[str, Any]]:
    """Every outside-system id recorded for a company."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT system, identifier FROM crm_company_identifiers "
            "WHERE tenant_id = %s AND company_id = %s ORDER BY system, identifier",
            (tenant_id, company_id),
        )
        return [{"system": r["system"], "identifier": r["identifier"]} for r in cur.fetchall()]


def set_company_parent(
    company_id: str, parent_company_id: str | None, *, tenant_id: str = DEFAULT_TENANT
) -> bool:
    """Place a company under ``parent_company_id``, or clear its parent with ``None``.

    Returns False when the company is not a live row of this tenant; raises
    ``ValueError`` for a parent outside the tenant or a hierarchy loop.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        _lock_hierarchy(cur, tenant_id)
        if parent_company_id is not None:
            _require_row(cur, "crm_companies", parent_company_id, tenant_id, "parent company")
            if str(parent_company_id) == str(company_id) or str(company_id) in _ancestor_ids(
                cur, str(parent_company_id)
            ):
                raise ValueError(
                    f"company {company_id} cannot be placed under itself or its own descendant"
                )
        try:
            cur.execute(
                "UPDATE crm_companies SET parent_company_id = %s, updated_at = NOW() "
                "WHERE id = %s AND tenant_id = %s AND deleted_at IS NULL",
                (parent_company_id, company_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
        except psycopg2.errors.CheckViolation as exc:
            conn.rollback()
            raise _as_value_error(exc) from exc
        except Exception:
            conn.rollback()
            raise
    if ok:
        _safe_audit(
            "update",
            "company",
            company_id,
            tenant_id=tenant_id,
            details={"fields": ["parent_company_id"], "parent_company_id": parent_company_id},
        )
    return ok


def list_company_children(
    company_id: str, *, tenant_id: str = DEFAULT_TENANT
) -> list[dict[str, Any]]:
    """The live companies directly under ``company_id``, by name."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT * FROM crm_companies WHERE parent_company_id = %s AND tenant_id = %s "
            "AND deleted_at IS NULL ORDER BY name, id",
            (company_id, tenant_id),
        )
        return [company_to_dict(r) for r in cur.fetchall()]


def get_company_parent_chain(
    company_id: str, *, tenant_id: str = DEFAULT_TENANT
) -> list[dict[str, Any]]:
    """The live companies above ``company_id``, nearest first. The chain stops at
    a deleted company rather than skipping it, so it never misses a level."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            WITH RECURSIVE up(id, parent, depth) AS (
                SELECT id, parent_company_id, 0 FROM crm_companies
                WHERE id = %s AND tenant_id = %s
                UNION ALL
                SELECT c.id, c.parent_company_id, up.depth + 1
                FROM crm_companies c JOIN up ON c.id = up.parent
                WHERE c.tenant_id = %s AND c.deleted_at IS NULL AND up.depth < %s
            )
            SELECT c.* FROM up JOIN crm_companies c ON c.id = up.id
            WHERE up.depth > 0
            ORDER BY up.depth
            """,
            (company_id, tenant_id, tenant_id, _MAX_HIERARCHY_DEPTH),
        )
        return [company_to_dict(r) for r in cur.fetchall()]


_AFFILIATION_SELECT = """
    SELECT a.*, p.first_name, p.last_name, c.name AS company_name
    FROM crm_affiliations a
    JOIN crm_people p ON p.id = a.person_id AND p.tenant_id = a.tenant_id
    JOIN crm_companies c ON c.id = a.company_id AND c.tenant_id = a.tenant_id
"""


def _affiliation_by_key(
    cur: Any, tenant_id: str, person_id: str, company_id: str, role: str
) -> dict[str, Any] | None:
    cur.execute(
        _AFFILIATION_SELECT
        + " WHERE a.tenant_id = %s AND a.person_id = %s AND a.company_id = %s AND a.role = %s",
        (tenant_id, person_id, company_id, role),
    )
    row = cur.fetchone()
    return affiliation_to_dict(row) if row else None


def set_affiliation(
    person_id: str,
    company_id: str,
    role: str,
    *,
    attributes: dict[str, Any] | None = None,
    is_active: bool = True,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any]:
    """Record that a person holds ``role`` at a company (one row per triple).

    Idempotent: a repeat with the same values writes nothing. ``attributes``
    replaces the stored object when given and leaves it as it is when
    ``None``. ``is_active=False`` closes the affiliation (``until`` = now);
    setting it active again re-opens it with a fresh ``since``. Roles are
    stored trimmed and lower-case. Returns the affiliation plus ``created``
    and ``changed``.
    """
    role = _normalize_role(role)
    if attributes is not None and not isinstance(attributes, dict):
        raise ValueError("attributes must be an object")
    attrs_json = json.dumps(attributes) if attributes is not None else None

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        # Company before person, the order a company merge locks them in.
        _require_row(cur, "crm_companies", company_id, tenant_id, "company", share=True)
        _require_row(cur, "crm_people", person_id, tenant_id, "person", share=True)
        try:
            cur.execute(
                """
                INSERT INTO crm_affiliations
                    (tenant_id, person_id, company_id, role, attributes, is_active, until)
                VALUES (%(t)s, %(p)s, %(c)s, %(r)s, COALESCE(%(a)s::jsonb, '{}'::jsonb),
                        %(act)s, CASE WHEN %(act)s THEN NULL ELSE now() END)
                ON CONFLICT ON CONSTRAINT crm_affiliations_key DO UPDATE SET
                    attributes = COALESCE(%(a)s::jsonb, crm_affiliations.attributes),
                    is_active = EXCLUDED.is_active,
                    since = CASE WHEN EXCLUDED.is_active AND NOT crm_affiliations.is_active
                                 THEN now() ELSE crm_affiliations.since END,
                    until = CASE WHEN EXCLUDED.is_active THEN NULL
                                 ELSE COALESCE(crm_affiliations.until, now()) END,
                    updated_at = now()
                WHERE crm_affiliations.is_active IS DISTINCT FROM EXCLUDED.is_active
                   OR (%(a)s::jsonb IS NOT NULL
                       AND crm_affiliations.attributes IS DISTINCT FROM %(a)s::jsonb)
                RETURNING (xmax = 0) AS inserted
                """,
                {
                    "t": tenant_id,
                    "p": str(person_id),
                    "c": str(company_id),
                    "r": role,
                    "a": attrs_json,
                    "act": bool(is_active),
                },
            )
            written = cur.fetchone()
            result = _affiliation_by_key(cur, tenant_id, str(person_id), str(company_id), role)
            conn.commit()
        except psycopg2.errors.CheckViolation as exc:
            conn.rollback()
            raise _as_value_error(exc) from exc
        except Exception:
            conn.rollback()
            raise
    assert result is not None  # the row was just written or already there
    created = bool(written and written["inserted"])
    if written:
        _safe_audit(
            "create" if created else "update",
            "affiliation",
            result["id"],
            tenant_id=tenant_id,
            details={
                "person_id": str(person_id),
                "company_id": str(company_id),
                "role": role,
                "is_active": bool(is_active),
                "tenant_id": tenant_id,
            },
        )
    return {**result, "created": created, "changed": written is not None}


def close_affiliation(
    person_id: str, company_id: str, role: str, *, tenant_id: str = DEFAULT_TENANT
) -> dict[str, Any] | None:
    """Close an affiliation: ``is_active`` false and ``until`` set. Nothing is deleted.

    Idempotent; returns the affiliation, or ``None`` when there is none.
    """
    role = _normalize_role(role)
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                "UPDATE crm_affiliations SET is_active = false, until = now(), updated_at = now() "
                "WHERE tenant_id = %s AND person_id = %s AND company_id = %s AND role = %s "
                "AND is_active RETURNING id",
                (tenant_id, str(person_id), str(company_id), role),
            )
            closed = cur.fetchone()
            result = _affiliation_by_key(cur, tenant_id, str(person_id), str(company_id), role)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    if closed and result:
        _safe_audit(
            "close", "affiliation", result["id"], tenant_id=tenant_id, details={"role": role}
        )
    return result


def _affiliation_filter(
    *,
    person_id: str | None,
    company_id: str | None,
    role: str | None,
    active_only: bool,
    tenant_id: str,
) -> tuple[str, list[Any]]:
    """The WHERE clause shared by the affiliation list, its page and its count."""
    conditions = [
        "a.tenant_id = %s",
        "p.deleted_at IS NULL",
        "c.deleted_at IS NULL",
    ]
    params: list[Any] = [tenant_id]
    if person_id is not None:
        conditions.append("a.person_id = %s")
        params.append(str(person_id))
    if company_id is not None:
        conditions.append("a.company_id = %s")
        params.append(str(company_id))
    if role is not None:
        conditions.append("a.role = %s")
        params.append(_normalize_role(role))
    if active_only:
        conditions.append("a.is_active")
    return " WHERE " + " AND ".join(conditions), params


def list_affiliations(
    *,
    person_id: str | None = None,
    company_id: str | None = None,
    role: str | None = None,
    active_only: bool = True,
    limit: int = 500,
    offset: int = 0,
    tenant_id: str = DEFAULT_TENANT,
) -> list[dict[str, Any]]:
    """Affiliations of live people at live companies, filtered by any of the arguments.

    At most ``limit`` rows from ``offset``, in a stable order; use
    :func:`list_affiliations_page` to learn how many there are in all.
    """
    where, params = _affiliation_filter(
        person_id=person_id,
        company_id=company_id,
        role=role,
        active_only=active_only,
        tenant_id=tenant_id,
    )
    params.extend([max(1, min(int(limit), 5000)), max(0, int(offset))])
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            _AFFILIATION_SELECT
            + where
            + " ORDER BY c.name, a.role, p.first_name, p.last_name, a.id LIMIT %s OFFSET %s",
            params,
        )
        return [affiliation_to_dict(r) for r in cur.fetchall()]


def count_affiliations(
    *,
    person_id: str | None = None,
    company_id: str | None = None,
    role: str | None = None,
    active_only: bool = True,
    tenant_id: str = DEFAULT_TENANT,
) -> int:
    """How many affiliations :func:`list_affiliations` would return without a limit."""
    where, params = _affiliation_filter(
        person_id=person_id,
        company_id=company_id,
        role=role,
        active_only=active_only,
        tenant_id=tenant_id,
    )
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT count(*) FROM crm_affiliations a "
            "JOIN crm_people p ON p.id = a.person_id AND p.tenant_id = a.tenant_id "
            "JOIN crm_companies c ON c.id = a.company_id AND c.tenant_id = a.tenant_id" + where,
            params,
        )
        row = cur.fetchone()
        return int(row[0] if row else 0)


def list_affiliations_page(
    *,
    person_id: str | None = None,
    company_id: str | None = None,
    role: str | None = None,
    active_only: bool = True,
    limit: int = 100,
    offset: int = 0,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any]:
    """One page of affiliations with the total, so a caller can tell a list was cut.

    Returns ``{"affiliations", "total", "offset", "limit", "hasMore"}``.
    """
    limit = max(1, min(int(limit), 5000))
    offset = max(0, int(offset))
    rows = list_affiliations(
        person_id=person_id,
        company_id=company_id,
        role=role,
        active_only=active_only,
        limit=limit,
        offset=offset,
        tenant_id=tenant_id,
    )
    total = count_affiliations(
        person_id=person_id,
        company_id=company_id,
        role=role,
        active_only=active_only,
        tenant_id=tenant_id,
    )
    return {
        "affiliations": rows,
        "total": total,
        "offset": offset,
        "limit": limit,
        "hasMore": offset + len(rows) < total,
    }


def get_company_view(
    company_id: str, *, tenant_id: str = DEFAULT_TENANT, person_id: str | None = None
) -> dict[str, Any] | None:
    """A company with its parent, parent chain, children, people by role (first 500,
    with ``affiliationsTotal``) and outside ids. ``person_id`` narrows the people
    and their total to that one person's rows."""
    company = get_company(company_id, tenant_id)
    if company is None:
        return None
    chain = get_company_parent_chain(company_id, tenant_id=tenant_id)
    return {
        "company": company,
        "parent": chain[0] if chain else None,
        "parentChain": chain,
        "children": list_company_children(company_id, tenant_id=tenant_id),
        "affiliations": list_affiliations(
            company_id=company_id, person_id=person_id, tenant_id=tenant_id
        ),
        # The list above stops at 500; the total says whether it was cut.
        "affiliationsTotal": count_affiliations(
            company_id=company_id, person_id=person_id, tenant_id=tenant_id
        ),
        "identifiers": list_company_identifiers(company_id, tenant_id=tenant_id),
    }


def _fold_affiliations(
    cur: Any, tenant_id: str, column: str, keeper_id: str, loser_id: str
) -> None:
    """Move the loser's affiliations to the keeper inside a merge.

    ``column`` is ``person_id`` (merging people) or ``company_id`` (merging
    companies). Where the keeper already holds the same role at the same
    counterpart, the two rows fold into the keeper's: active if either was,
    the earlier ``since``, attributes combined (the keeper's keys win), and
    the loser's row is removed.
    """
    other = {"person_id": "company_id", "company_id": "person_id"}[column]
    match = (
        f"k.tenant_id = %(t)s AND l.tenant_id = %(t)s AND k.{column} = %(keeper)s "
        f"AND l.{column} = %(loser)s AND k.{other} = l.{other} AND k.role = l.role"
    )
    params = {"t": tenant_id, "keeper": keeper_id, "loser": loser_id}
    cur.execute(
        f"""
        UPDATE crm_affiliations k SET
            attributes = l.attributes || k.attributes,
            is_active = k.is_active OR l.is_active,
            since = LEAST(k.since, l.since),
            until = CASE WHEN k.is_active OR l.is_active THEN NULL
                         ELSE GREATEST(k.until, l.until) END,
            updated_at = now()
        FROM crm_affiliations l WHERE {match}
        """,  # noqa: S608 - column names from the constant map above
        params,
    )
    cur.execute(f"DELETE FROM crm_affiliations l USING crm_affiliations k WHERE {match}", params)  # noqa: S608
    cur.execute(
        f"UPDATE crm_affiliations SET {column} = %(keeper)s, updated_at = now() "  # noqa: S608
        f"WHERE tenant_id = %(t)s AND {column} = %(loser)s",
        params,
    )


def _merge_company_hierarchy(
    cur: Any, tenant_id: str, keeper_id: str, loser_id: str, loser_parent: str | None
) -> None:
    """Re-parent the loser's children onto the keeper without making a loop."""
    # A keeper somewhere under the loser first moves up to the loser's place,
    # or re-parenting the loser's children onto it would close a loop.
    if loser_id in _ancestor_ids(cur, keeper_id):
        cur.execute(
            "UPDATE crm_companies SET parent_company_id = %s, updated_at = NOW() WHERE id = %s",
            (loser_parent, keeper_id),
        )
    cur.execute(
        "UPDATE crm_companies SET parent_company_id = %s, updated_at = NOW() "
        "WHERE parent_company_id = %s AND id <> %s AND tenant_id = %s",
        (keeper_id, loser_id, keeper_id, tenant_id),
    )
    # An orphan keeper takes the loser's parent, unless that parent sits under the keeper.
    cur.execute("SELECT parent_company_id FROM crm_companies WHERE id = %s", (keeper_id,))
    row = cur.fetchone()
    keeper_parent = row["parent_company_id"] if row else None
    if (
        keeper_parent is None
        and loser_parent
        and loser_parent != keeper_id
        and keeper_id not in _ancestor_ids(cur, loser_parent)
    ):
        cur.execute(
            "UPDATE crm_companies SET parent_company_id = %s, updated_at = NOW() WHERE id = %s",
            (loser_parent, keeper_id),
        )


# ─── Notes ───────────────────────────────────────────────────────────────


def create_note(
    title: str,
    body: str,
    person_id: str | None = None,
    company_id: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
    *,
    note_id: str | None = None,
    effect_id: str | None = None,
) -> str | dict[str, Any] | None:
    """Create a note. Returns note UUID, or ``None`` on failure.

    With ``effect_id`` (the engine's dispatch, which needs to tell them apart)
    a failure before COMMIT returns a not-applied error dict instead, and
    ``None`` means the outcome is unknown (lost at or after COMMIT). Without
    it the result stays ``str | None``: callers outside the engine test it for
    truth.
    """
    note_id = note_id or str(uuid.uuid4())
    if effect_id:
        refused = _mark_keyed("note", tenant_id, effect_id)
        if refused is not None:
            return refused
    committing = False
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            if effect_id:
                effect_writes.hold_write(cur, effect_id)
            cur.execute(
                """
                INSERT INTO crm_notes (id, title, body, person_id, company_id, tenant_id)
                VALUES (%s, %s, %s, %s, %s, %s)
            """,
                (note_id, title, body, person_id, company_id, tenant_id),
            )
            if person_id:
                cur.execute(
                    """
                    INSERT INTO timeline_activity
                        (tenant_id, person_id, occurred_at, activity_type,
                         source_table, source_id, title, snippet)
                    VALUES (%s, %s, NOW(), 'note', 'crm_notes', %s, %s, %s)
                    ON CONFLICT (tenant_id, source_table, source_id) DO NOTHING
                    """,
                    (tenant_id, person_id, note_id, title, (body or "")[:200]),
                )
            if effect_id and not effect_writes.claim_commit(cur, tenant_id, effect_id):
                conn.rollback()
                return _settled("note")
            committing = True
            conn.commit()
            _safe_audit("create", "note", note_id, details={"title": title})
            return note_id
        except Exception as e:
            if committing:
                logger.error("Note create outcome unknown (failed at or after commit): %s", e)
                return None
            conn.rollback()
            logger.error("Failed to create note: %s", e)
            return _not_written("note", e) if effect_id else None


def get_note(
    note_id: str,
    tenant_id: str = DEFAULT_TENANT,
    *,
    scope: DataScope | None = None,
) -> dict[str, Any] | None:
    """Get a note by ID.

    ``scope``: restricted callers only see notes linked to their own
    ``person_id`` or unlinked (org-general, ``person_id IS NULL``) notes.
    """
    conditions = ["id = %s", "deleted_at IS NULL", "tenant_id = %s"]
    params: list[Any] = [note_id, tenant_id]
    if scope is not None and scope.restricted:
        conditions.append("(person_id = %s OR person_id IS NULL)")
        params.append(scope.person_id)
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            f"SELECT * FROM crm_notes WHERE {' AND '.join(conditions)}",
            params,
        )
        row = cur.fetchone()
        return note_to_dict(row) if row else None


def list_notes(
    person_id: str | None = None,
    company_id: str | None = None,
    limit: int = 50,
    tenant_id: str = DEFAULT_TENANT,
    *,
    scope: DataScope | None = None,
) -> list[dict[str, Any]]:
    """List notes with optional person/company filter.

    ``scope``: restricted callers only see notes linked to their own
    ``person_id`` or unlinked (org-general, ``person_id IS NULL``) notes.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        conditions = ["deleted_at IS NULL", "tenant_id = %s"]
        params: list[Any] = [tenant_id]
        if person_id:
            conditions.append("person_id = %s")
            params.append(person_id)
        if company_id:
            conditions.append("company_id = %s")
            params.append(company_id)
        if scope is not None and scope.restricted:
            conditions.append("(person_id = %s OR person_id IS NULL)")
            params.append(scope.person_id)
        params.append(limit)
        cur.execute(
            f"SELECT * FROM crm_notes WHERE {' AND '.join(conditions)} "
            f"ORDER BY created_at DESC LIMIT %s",
            params,
        )
        return [note_to_dict(r) for r in cur.fetchall()]


def update_note(note_id: str, tenant_id: str = DEFAULT_TENANT, **fields: Any) -> bool:
    """Update a note. Accepted: title, body, person_id, company_id."""
    col_map = {
        "title": "title",
        "body": "body",
        "person_id": "person_id",
        "company_id": "company_id",
    }
    sets: list[str] = []
    vals: list[Any] = []
    for key, col in col_map.items():
        if key in fields and fields[key] is not None:
            sets.append(f"{col} = %s")
            vals.append(fields[key])
    if not sets:
        return False
    sets.append("updated_at = NOW()")
    vals.extend([note_id, tenant_id])
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                f"UPDATE crm_notes SET {', '.join(sets)} WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s",
                vals,
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            if ok:
                _safe_audit("update", "note", note_id, details={"fields": list(fields.keys())})
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to update note %s: %s", note_id, e)
            return False


def delete_note(note_id: str, tenant_id: str = DEFAULT_TENANT) -> bool:
    """Soft-delete a note."""
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE crm_notes SET deleted_at = NOW(), updated_at = NOW() "
                "WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s",
                (note_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            if ok:
                _safe_audit("delete", "note", note_id)
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to delete note %s: %s", sanitize_log(note_id), e)
            return False


# ─── Tasks ───────────────────────────────────────────────────────────────

# Valid status transitions (from -> set of allowed targets)
VALID_TRANSITIONS: dict[str, set[str]] = {
    "TODO": {"IN_PROGRESS"},
    "IN_PROGRESS": {"REVIEW", "TODO", "DONE"},
    "REVIEW": {"DONE", "IN_PROGRESS", "TODO"},
    "DONE": {"TODO"},
}

# SLA deadlines by priority
SLA_DEADLINES: dict[str, timedelta] = {
    "urgent": timedelta(minutes=30),
    "high": timedelta(hours=2),
    "normal": timedelta(hours=8),
    "low": timedelta(hours=24),
}


def _validate_transition(
    current: str, target: str, resolution: str | None = None
) -> tuple[bool, str]:
    """Validate a status transition. Returns (ok, reason)."""
    allowed = VALID_TRANSITIONS.get(current)
    if allowed is None:
        return False, f"Unknown current status '{current}'"
    if target not in allowed:
        return (
            False,
            f"Cannot transition from {current} to {target}. Allowed: {', '.join(sorted(allowed))}",
        )
    if target == "DONE" and current == "REVIEW" and not resolution:
        return False, "REVIEW -> DONE requires a resolution"
    return True, ""


def _compute_sla_deadline(priority: str) -> datetime | None:
    """Compute SLA deadline from priority."""
    delta = SLA_DEADLINES.get(priority)
    if delta is None:
        return None
    return datetime.now(UTC) + delta


def _record_transition(
    cur: Any,
    task_id: str,
    from_status: str | None,
    to_status: str,
    changed_by: str | None = None,
    reason: str | None = None,
    metadata: dict[str, Any] | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> None:
    """Append a row to crm_task_history."""
    cur.execute(
        """INSERT INTO crm_task_history (id, task_id, from_status, to_status, changed_by, reason, metadata, tenant_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            str(uuid.uuid4()),
            task_id,
            from_status,
            to_status,
            changed_by,
            reason,
            json.dumps(metadata) if metadata else None,
            tenant_id,
        ),
    )


def _check_subtask_completion(cur: Any, task_id: str) -> str | None:
    """Check if child tasks are incomplete. Returns warning message or None."""
    cur.execute(
        """SELECT COUNT(*) AS total,
                  COUNT(*) FILTER (WHERE status != 'DONE') AS incomplete
           FROM crm_tasks
           WHERE parent_task_id = %s AND deleted_at IS NULL""",
        (task_id,),
    )
    row = cur.fetchone()
    if row and row["total"] > 0 and row["incomplete"] > 0:
        return f"{row['incomplete']} of {row['total']} subtasks are not DONE"
    return None


def build_dedup_marker(key_name: str, key_value: str) -> str:
    """Canonical body marker for dedup lookups: ``"<key>: <value>"``.

    Single source of truth shared by writers (which embed the marker in a
    task body) and ``find_task_by_dedup_key`` (which searches for it via
    ``LIKE``). Deriving both sides from this helper guarantees the embedded
    marker and the search pattern can never drift apart.
    """
    return f"{key_name}: {key_value}"


def find_task_by_dedup_key(
    key_name: str,
    key_value: str,
    include_recently_resolved: bool = True,
    assigned_to_agent: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any] | None:
    """Find a task containing a dedup key pattern in its body.

    Searches for the marker built by :func:`build_dedup_marker`
    (``"{key_name}: {key_value}"``) in the task body.
    When include_recently_resolved=True (default), also matches tasks resolved
    within the last 72 hours to prevent recreation of resolved tasks.
    When assigned_to_agent is provided, only matches tasks assigned to that agent.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        if include_recently_resolved:
            resolved_clause = "(resolved_at IS NULL OR resolved_at > NOW() - INTERVAL '72 hours')"
        else:
            resolved_clause = "resolved_at IS NULL"
        agent_clause = ""
        params: list[Any] = [f"%{build_dedup_marker(key_name, key_value)}%"]
        if assigned_to_agent:
            agent_clause = "AND assigned_to_agent = %s"
            params.append(assigned_to_agent)
        params.append(tenant_id)
        query = f"""
            SELECT id, title, status FROM crm_tasks
            WHERE body LIKE %s
              AND {resolved_clause}
              {agent_clause}
              AND deleted_at IS NULL
              AND tenant_id = %s
            LIMIT 1
        """
        cur.execute(query, params)
        row = cur.fetchone()
        if row:
            return dict(row)
        return None


def find_task_by_thread_id(
    thread_id: str,
    assigned_to_agent: str | None = None,
    include_recently_resolved: bool = False,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any] | None:
    """Find a task containing a threadId in its body (backward compat wrapper)."""
    return find_task_by_dedup_key(
        "threadId",
        thread_id,
        include_recently_resolved=include_recently_resolved,
        assigned_to_agent=assigned_to_agent,
        tenant_id=tenant_id,
    )


_FK_VIOLATION = "23503"


def classify_create_task_error(
    exc: BaseException, parent_task_id: str | None
) -> dict[str, Any] | None:
    """Return a settled error dict when a create_* failure is a known input error.

    A ``parent_task_id`` foreign-key violation means the INSERT wrote nothing, so
    the outcome is fully known. Returning ``None`` for it would make the tool
    handler report ``outcome_unknown``, which fences every later ``create_task``
    for that principal with no sanctioned way to settle it.
    Anything we cannot classify stays ``None``, leaving recovery unchanged.
    """
    if not parent_task_id or getattr(exc, "pgcode", None) != _FK_VIOLATION:
        return None
    constraint = getattr(getattr(exc, "diag", None), "constraint_name", None) or ""
    if constraint and "parent_task_id" not in constraint:
        # A different FK (person, company, tenant) - not ours to reinterpret.
        return None
    return {
        "error": f"parentTaskId does not exist: {parent_task_id}",
        "code": "invalid_parent_task",
        "outcome_unknown": False,
        "retryable": False,
        "applied": False,
    }


def _not_written(kind: str, exc: BaseException | None = None) -> dict[str, Any]:
    """The result of a create whose transaction never committed: nothing was written."""
    reason = f" ({type(exc).__name__})" if exc is not None else ""
    return {
        "error": f"Failed to create {kind}: nothing was written{reason}",
        "applied": False,
        "outcome_unknown": False,
        "retryable": False,
    }


def _mark_keyed(kind: str, tenant_id: str, effect_id: str) -> dict[str, Any] | None:
    """Commit the keyed-write record before the write; a refusal dict, or None to go on."""
    try:
        with get_connection() as conn:
            marked = effect_writes.mark_keyed(conn.cursor(), tenant_id, effect_id)
    except Exception as e:
        logger.error("Failed to create %s: %s", kind, e)
        return _not_written(kind, e)
    return None if marked else _settled(kind)


def _settled(kind: str) -> dict[str, Any]:
    """A late write of an attempt the read-back already settled as not applied."""
    return {
        "error": f"The {kind} was not created: this attempt was already recorded as not applied",
        "applied": False,
        "outcome_unknown": False,
        "retryable": False,
    }


def create_task(
    title: str,
    body: str | None = None,
    status: str = "TODO",
    due_at: str | None = None,
    person_id: str | None = None,
    company_id: str | None = None,
    created_by_agent: str | None = None,
    assigned_to_agent: str | None = None,
    priority: str = "normal",
    tags: list[str] | None = None,
    parent_task_id: str | None = None,
    requires_human: bool = False,
    objective: str | None = None,
    next_action: str | None = None,
    next_action_agent: str | None = None,
    blockers: list[dict[str, Any]] | None = None,
    question_for_operator: str | None = None,
    autonomy_budget: dict[str, Any] | None = None,
    follow_up_at: str | datetime | None = None,
    tenant_id: str = DEFAULT_TENANT,
    *,
    task_id: str | None = None,
    publish_assigned: bool = True,
    effect_id: str | None = None,
) -> str | dict[str, Any] | None:
    """Create a task. Returns task UUID, or ``{"error": reason}`` on validation failure.

    ``publish_assigned=False`` creates an assigned task without publishing
    ``crm:task.assigned``: the runner's own auto-task (the run IS the agent's
    work on it, so starting the agent again for it would be a second run).

    ``follow_up_at`` (optional): when set in the future, the task is treated as
    snoozed — filtered out of the thread pool and drain queue. When the time
    passes, ``resurface_due_followups()`` clears the field and the task flows
    back into normal queues.

    ``autonomy_budget`` (optional): must validate against ``autonomy.validate_budget``.
    Malformed budgets return an error dict instead of silently degrading the planner.

    ``effect_id`` (the effect journal's reserved id; the engine's dispatch
    only) ties the write to its read-back (``robothor.db.effect_writes``). With
    it, a failure before COMMIT, which wrote nothing, returns a not-applied
    error dict, and ``None`` means the one unknown case, a failure at or after
    COMMIT. Without it a failed insert returns ``None``, as callers outside the
    engine expect.
    """
    if autonomy_budget is not None:
        ok, reason = validate_budget(autonomy_budget)
        if not ok:
            return {"error": reason}
    task_id = task_id or str(uuid.uuid4())
    sla_deadline = _compute_sla_deadline(priority)
    started = datetime.now(UTC) if status == "IN_PROGRESS" else None
    blockers_json = json.dumps(blockers or [])
    autonomy_json = json.dumps(autonomy_budget or {})
    if effect_id:
        refused = _mark_keyed("task", tenant_id, effect_id)
        if refused is not None:
            return refused
    committing = False
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            from robothor.goals.runtime import link_created_task, prepare_task

            if effect_id:
                effect_writes.hold_write(cur, effect_id)

            existing_goal_task = prepare_task(cur, tenant_id, title, body, assigned_to_agent)
            if existing_goal_task:
                return existing_goal_task
            cur.execute(
                """
                INSERT INTO crm_tasks (id, title, body, status, due_at, person_id, company_id,
                                       created_by_agent, assigned_to_agent, priority, tags,
                                       parent_task_id, sla_deadline_at, started_at, requires_human,
                                       objective, next_action, next_action_agent,
                                       blockers, question_for_operator, autonomy_budget,
                                       follow_up_at, tenant_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s::jsonb, %s, %s::jsonb,
                        %s, %s)
            """,
                (
                    task_id,
                    title,
                    body,
                    status,
                    due_at,
                    person_id,
                    company_id,
                    created_by_agent,
                    assigned_to_agent,
                    priority,
                    tags or [],
                    parent_task_id,
                    sla_deadline,
                    started,
                    requires_human,
                    objective,
                    next_action,
                    next_action_agent,
                    blockers_json,
                    question_for_operator,
                    autonomy_json,
                    follow_up_at,
                    tenant_id,
                ),
            )
            link_created_task(cur, tenant_id, task_id)
            _record_transition(
                cur,
                task_id,
                None,
                status,
                changed_by=created_by_agent or "system",
                reason="Task created",
                tenant_id=tenant_id,
            )
            if person_id:
                cur.execute(
                    """
                    INSERT INTO timeline_activity
                        (tenant_id, person_id, occurred_at, activity_type,
                         source_table, source_id, title, snippet, agent_id, metadata)
                    VALUES (%s, %s, NOW(), 'task', 'crm_tasks', %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (tenant_id, source_table, source_id) DO NOTHING
                    """,
                    (
                        tenant_id,
                        person_id,
                        task_id,
                        title,
                        (body or "")[:200] if body else None,
                        created_by_agent,
                        json.dumps({"status": status, "priority": priority}),
                    ),
                )
            if effect_id and not effect_writes.claim_commit(cur, tenant_id, effect_id):
                conn.rollback()
                return _settled("task")
            committing = True
            conn.commit()
            _safe_audit(
                "create",
                "task",
                task_id,
                details={
                    "title": title,
                    "assigned_to_agent": assigned_to_agent,
                    "created_by_agent": created_by_agent,
                    "priority": priority,
                },
            )
            # Publish event to Redis Streams for reactive agent coordination
            try:
                from robothor.events.bus import publish as publish_event

                publish_event(
                    stream="crm",
                    event_type="task.created",
                    payload={
                        "task_id": task_id,
                        "title": title,
                        "assigned_to_agent": assigned_to_agent,
                        "created_by_agent": created_by_agent,
                        "priority": priority,
                        "tags": tags or [],
                        "requires_human": requires_human,
                    },
                    source="crm_dal",
                    actor=created_by_agent or "system",
                    tenant_id=tenant_id,
                )
            except Exception:
                logger.warning("Failed to publish task.created event", exc_info=True)
            if assigned_to_agent and publish_assigned:
                publish_task_assigned(
                    tenant_id,
                    actor=created_by_agent or "system",
                    task_id=task_id,
                    assigned_to_agent=assigned_to_agent,
                    tags=tags or [],
                    person_id=person_id,
                    company_id=company_id,
                    created_by_agent=created_by_agent,
                )
            return task_id
        except Exception as e:
            if committing:
                # Lost at or after COMMIT: the task may exist. The read-back decides.
                logger.error("Task create outcome unknown (failed at or after commit): %s", e)
                return None
            conn.rollback()
            classified = classify_create_task_error(e, parent_task_id)
            if classified is not None:
                # Deterministic input error: nothing was written. Say so, so the
                # effect settles as not_applied instead of fencing the principal
                # forever behind an unresolvable outcome_unknown.
                logger.error("Rejected task create (parent_task_id=%s): %s", parent_task_id, e)
                return classified
            # Failed before COMMIT: the transaction rolled back, nothing was
            # written. Only the engine (effect_id) is told so; other callers
            # test the result for truth and keep getting None.
            logger.error("Failed to create task: %s", e)
            return _not_written("task", e) if effect_id else None


def get_task(
    task_id: str,
    tenant_id: str = DEFAULT_TENANT,
    *,
    scope: DataScope | None = None,
) -> dict[str, Any] | None:
    """Get a task by ID.

    ``scope``: restricted callers only see tasks linked to their own
    ``person_id`` or unlinked (org-general, ``person_id IS NULL``) tasks.
    """
    conditions = ["id = %s", "deleted_at IS NULL", "tenant_id = %s"]
    params: list[Any] = [task_id, tenant_id]
    if scope is not None and scope.restricted:
        conditions.append("(person_id = %s OR person_id IS NULL)")
        params.append(scope.person_id)
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            f"SELECT * FROM crm_tasks WHERE {' AND '.join(conditions)}",
            params,
        )
        row = cur.fetchone()
        return task_to_dict(row) if row else None


def list_tasks(
    status: str | None = None,
    person_id: str | None = None,
    limit: int = 50,
    assigned_to_agent: str | None = None,
    created_by_agent: str | None = None,
    tags: list[str] | None = None,
    priority: str | None = None,
    parent_task_id: str | None = None,
    exclude_resolved: bool = True,
    requires_human: bool | None = None,
    include_snoozed: bool = False,
    tenant_id: str = DEFAULT_TENANT,
    *,
    scope: DataScope | None = None,
    overdue: bool = False,
    unowned: bool = False,
) -> list[dict[str, Any]]:
    """List tasks with optional filters.

    The case filters (``docs/CRM_DATA_FABRIC.md``, "Cases"): ``overdue`` keeps
    tasks whose ``due_at`` has passed; ``unowned`` keeps tasks no agent owns or
    that wait on a person (``requires_human``). Either one excludes resolved
    tasks whatever ``exclude_resolved`` or ``status`` say, with the predicate
    the ``crm.cases_overdue`` doctor check uses (``IS DISTINCT FROM``, so a
    task with no status is kept). ``overdue`` lists the oldest due first.

    By default, tasks with a future ``follow_up_at`` are hidden (they're
    "snoozing" until the resurface job clears the field). Pass
    ``include_snoozed=True`` to see them anyway (useful for debugging /
    operator listings).

    ``scope``: restricted callers only see tasks linked to their own
    ``person_id`` or unlinked (org-general, ``person_id IS NULL``) tasks.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        conditions = ["deleted_at IS NULL", "tenant_id = %s"]
        params: list[Any] = [tenant_id]
        if status:
            conditions.append("status = %s")
            params.append(status)
        if person_id:
            conditions.append("person_id = %s")
            params.append(person_id)
        if assigned_to_agent:
            conditions.append("assigned_to_agent = %s")
            params.append(assigned_to_agent)
        if created_by_agent:
            conditions.append("created_by_agent = %s")
            params.append(created_by_agent)
        if tags:
            conditions.append("tags @> %s")
            params.append(tags)
        if priority:
            conditions.append("priority = %s")
            params.append(priority)
        if parent_task_id:
            conditions.append("parent_task_id = %s")
            params.append(parent_task_id)
        if overdue or unowned:
            conditions.append("status IS DISTINCT FROM 'DONE'")
        elif exclude_resolved and not status:
            conditions.append("status != 'DONE'")
        if requires_human is not None:
            conditions.append("requires_human = %s")
            params.append(requires_human)
        if overdue:
            conditions.append("due_at < NOW()")
        if unowned:
            conditions.append("(assigned_to_agent IS NULL OR requires_human IS TRUE)")
        # Filter out tasks that are snoozing (follow_up_at in the future).
        # The resurface job clears follow_up_at when it's due; this filter is
        # the user-visible side of the snooze semantic.
        if not include_snoozed:
            conditions.append("(follow_up_at IS NULL OR follow_up_at <= NOW())")
        if scope is not None and scope.restricted:
            conditions.append("(person_id = %s OR person_id IS NULL)")
            params.append(scope.person_id)
        params.append(limit)
        order = "due_at ASC" if overdue else "created_at DESC"
        cur.execute(
            f"SELECT * FROM crm_tasks WHERE {' AND '.join(conditions)} ORDER BY {order} LIMIT %s",
            params,
        )
        return [task_to_dict(r) for r in cur.fetchall()]


def update_task(
    task_id: str,
    changed_by: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
    *,
    add_tags: list[str] | None = None,
    remove_tags: list[str] | None = None,
    allow_dropping_engine_tags: bool = False,
    expected_rev: int | None = None,
    **fields: Any,
) -> bool | dict[str, Any]:
    """Update a task. With ``expected_rev``, False when it changed since.

    Accepted: title, body, status, due_at, person_id, company_id,
              created_by_agent, assigned_to_agent, priority, tags,
              parent_task_id, resolved_at, resolution, requires_human,
              follow_up_at (an explicit None clears it).

    Tags (``robothor.crm.task_tags``): ``tags`` replaces the base list, then
    ``remove_tags`` removes and ``add_tags`` appends, all applied to the task's
    current tags under a row lock in this one transaction. An engine-owned tag
    the task carries is kept unless ``allow_dropping_engine_tags``. When any tag
    argument is given, success returns ``{"success": True, "tags": [...],
    "kept_engine_tags": [...]}``.

    When a status transition is requested:
    - Validates against VALID_TRANSITIONS
    - Records history in crm_task_history
    - Returns dict with warning if subtasks are incomplete
    - Returns ``{"error": reason, "from": ..., "to": ...}`` on invalid transition

    Returns True on success, dict on transition with details, False if not found.
    """
    from robothor.crm.task_tags import tag_list_error

    new_status = fields.get("status")
    for name, value in (
        ("tags", fields.get("tags")),
        ("add_tags", add_tags),
        ("remove_tags", remove_tags),
    ):
        bad = tag_list_error(name, value)
        if bad is not None:
            return bad
    tag_edit = any(v is not None for v in (fields.get("tags"), add_tags, remove_tags))

    col_map = {
        "title": "title",
        "body": "body",
        "status": "status",
        "due_at": "due_at",
        "person_id": "person_id",
        "company_id": "company_id",
        "created_by_agent": "created_by_agent",
        "assigned_to_agent": "assigned_to_agent",
        "priority": "priority",
        "parent_task_id": "parent_task_id",
        "resolved_at": "resolved_at",
        "resolution": "resolution",
        "requires_human": "requires_human",
        "objective": "objective",
        "next_action": "next_action",
        "next_action_agent": "next_action_agent",
        "question_for_operator": "question_for_operator",
        "follow_up_at": "follow_up_at",
    }
    sets: list[str] = []
    vals: list[Any] = []
    for key, col in col_map.items():
        if key in fields and fields[key] is not None:
            sets.append(f"{col} = %s")
            vals.append(fields[key])
    # An explicit follow_up_at=None clears it (disarms task.due); every other
    # None field means "leave alone". Tags are written by the tag edit below.
    if "follow_up_at" in fields and fields["follow_up_at"] is None:
        sets.append("follow_up_at = NULL")
    # JSONB fields
    if "blockers" in fields and fields["blockers"] is not None:
        sets.append("blockers = %s::jsonb")
        vals.append(json.dumps(fields["blockers"]))
    if "autonomy_budget" in fields and fields["autonomy_budget"] is not None:
        ok, reason = validate_budget(fields["autonomy_budget"])
        if not ok:
            return {"error": reason}
        sets.append("autonomy_budget = %s::jsonb")
        vals.append(json.dumps(fields["autonomy_budget"]))
    if not sets and not tag_edit:
        return False
    sets.append("updated_at = NOW()")
    vals.extend([task_id, tenant_id])
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            current_status = None
            subtask_warning = None
            # The task as it was, when this call sets its agent: a change of
            # agent is published as task.assigned once the update commits.
            before = None
            if fields.get("assigned_to_agent") is not None:
                cur.execute(
                    "SELECT assigned_to_agent, tags, person_id, company_id, created_by_agent "
                    "FROM crm_tasks WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s",
                    (task_id, tenant_id),
                )
                before = cur.fetchone()
            edit = None
            current_tags: list[str] = []
            if new_status or tag_edit:
                # One locked read: the status to validate a transition against,
                # and the tags an edit applies to.
                cur.execute(
                    "SELECT status, tags FROM crm_tasks "
                    "WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s FOR UPDATE",
                    (task_id, tenant_id),
                )
                row = cur.fetchone()
                if not row:
                    conn.rollback()  # release the row lock now, not at pool return
                    return False
                current_status = row["status"]
                current_tags = list(row.get("tags") or [])
            if tag_edit:
                from robothor.crm.task_tags import apply_tag_edit

                edit = apply_tag_edit(
                    current_tags,
                    tags=fields.get("tags"),
                    add=add_tags,
                    remove=remove_tags,
                    allow_dropping_engine_tags=allow_dropping_engine_tags,
                )
                sets.insert(-1, "tags = %s")
                vals.insert(-2, edit.tags)
            if new_status and current_status is not None and current_status != new_status:
                ok, reason = _validate_transition(
                    current_status, new_status, fields.get("resolution")
                )
                if not ok:
                    conn.rollback()
                    return {"error": reason, "from": current_status, "to": new_status}
                # Auto-set started_at on first move to IN_PROGRESS
                if new_status == "IN_PROGRESS":
                    sets.insert(-1, "started_at = COALESCE(started_at, NOW())")
                # Check subtask completion (soft gate)
                if new_status in ("REVIEW", "DONE"):
                    subtask_warning = _check_subtask_completion(cur, task_id)

            unchanged, rev = _unchanged_since(expected_rev)
            cur.execute(
                f"UPDATE crm_tasks SET {', '.join(sets)} WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s{unchanged}",
                [*vals, *rev],
            )
            ok_bool: bool = cur.rowcount > 0
            # Record transition history
            if ok_bool and new_status and current_status and current_status != new_status:
                _record_transition(
                    cur,
                    task_id,
                    current_status,
                    new_status,
                    changed_by=changed_by,
                    reason=fields.get("resolution"),
                    metadata={"subtask_warning": subtask_warning} if subtask_warning else None,
                    tenant_id=tenant_id,
                )
            conn.commit()
            if ok_bool:
                audited = list(fields.keys()) + ["tags"] * (
                    edit is not None and "tags" not in fields
                )
                _safe_audit("update", "task", task_id, details={"fields": audited})
                if new_status and current_status and current_status != new_status:
                    _publish_room_task(tenant_id, task_id)
                # An agent named (not "", which unassigns) and different from before.
                if (
                    before
                    and fields["assigned_to_agent"]
                    and before["assigned_to_agent"] != fields["assigned_to_agent"]
                ):
                    publish_task_assigned(
                        tenant_id,
                        actor=changed_by or "system",
                        task_id=task_id,
                        assigned_to_agent=fields["assigned_to_agent"],
                        # The tags as written, engine-owned ones included.
                        tags=(edit.tags if edit is not None else before["tags"]) or [],
                        person_id=_coalesce(fields.get("person_id"), before["person_id"]),
                        company_id=_coalesce(fields.get("company_id"), before["company_id"]),
                        created_by_agent=_coalesce(
                            fields.get("created_by_agent"), before["created_by_agent"]
                        ),
                    )
                result: dict[str, Any] = {"success": True}
                if edit is not None:
                    result["tags"] = edit.tags
                    result["kept_engine_tags"] = edit.kept_engine_tags
                if subtask_warning:
                    result["warning"] = subtask_warning
                if len(result) > 1:
                    return result
            return ok_bool
        except Exception as e:
            conn.rollback()
            logger.error("Failed to update task %s: %s", sanitize_log(task_id), e)
            return False


def _coalesce(value: Any, fallback: Any) -> Any:
    return fallback if value is None else value


def publish_task_assigned(
    tenant_id: str,
    *,
    actor: str,
    task_id: str,
    assigned_to_agent: str,
    tags: list[str],
    person_id: str | None,
    company_id: str | None,
    created_by_agent: str | None,
    handed_over: bool = False,
) -> bool:
    """Publish ``crm:task.assigned``: the task now belongs to ``assigned_to_agent``.

    An agent whose manifest hooks this event with ``match:
    {assigned_to_agent: <its id>}`` is started with the task id
    (robothor.engine.hooks). ``actor`` is who assigned it, so an agent that
    assigns a task to itself does not start itself. ``handed_over`` marks a job
    from a private chat, which the engine starts whatever the manifest hooks.
    False when it could not be published, which starts nobody.
    """
    try:
        from robothor.events.bus import publish as publish_event

        sent = publish_event(
            stream="crm",
            event_type="task.assigned",
            payload={
                "task_id": task_id,
                # One id per assignment: the same assignment delivered twice is
                # one run; unassigned and assigned back is a new one.
                "assignment_id": str(uuid.uuid4()),
                "assigned_to_agent": assigned_to_agent,
                "tags": tags,
                "person_id": person_id,
                "company_id": company_id,
                "created_by_agent": created_by_agent,
                **({"handed_over": True} if handed_over else {}),
            },
            source="crm_dal",
            actor=actor,
            tenant_id=tenant_id,
        )
        return sent is not None
    except Exception:
        logger.warning(
            "Failed to publish task.assigned for %s", sanitize_log(task_id), exc_info=True
        )
        return False


def _publish_room_task(tenant_id: str, task_id: str) -> None:
    """Tell every workspace the task is linked to that it changed (ids only), and
    the private chat it was handed over from how it ended."""
    try:
        from robothor.rooms.tasks import publish_task_changed

        publish_task_changed(tenant_id, task_id)
    except Exception:
        logger.warning("Failed to publish room.task for %s", sanitize_log(task_id), exc_info=True)
    try:
        from robothor.assistant.handoff import task_changed

        task_changed(tenant_id, task_id)
    except Exception as e:  # its text could quote the chat
        logger.warning("Failed to answer a hand-off: %s", type(e).__name__)


def set_next_action(
    task_id: str,
    next_action: str,
    agent: str | None = None,
    by: str = "planner",
    planner_version: int = 1,
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Set the forward planner's inferred next step for a task.

    Writes next_action + next_action_agent + last_planned_at + planner_version
    and records a crm_task_history row tagged kind=plan so the transition is
    visible in the audit log.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            # Fetch current status — history rows require non-null to_status
            # even for non-transition events like plan-only writes.
            cur.execute(
                "SELECT status FROM crm_tasks WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s",
                (task_id, tenant_id),
            )
            row = cur.fetchone()
            if not row:
                return False
            current_status = row["status"]
            cur.execute(
                """UPDATE crm_tasks
                   SET next_action = %s,
                       next_action_agent = %s,
                       last_planned_at = NOW(),
                       planner_version = %s,
                       updated_at = NOW()
                   WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s""",
                (next_action, agent, planner_version, task_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            if ok:
                cur.execute(
                    """INSERT INTO crm_task_history
                           (id, task_id, from_status, to_status, changed_by, reason, metadata, tenant_id)
                       VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)""",
                    (
                        str(uuid.uuid4()),
                        task_id,
                        current_status,
                        current_status,
                        by,
                        next_action,
                        json.dumps({"kind": "plan", "agent": agent}),
                        tenant_id,
                    ),
                )
            conn.commit()
            if ok:
                _safe_audit(
                    "plan",
                    "task",
                    task_id,
                    details={"next_action": next_action, "agent": agent, "by": by},
                )
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to set_next_action on %s: %s", task_id, e)
            return False


def set_question(
    task_id: str,
    question: str,
    by: str = "planner",
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Handoff to the operator — write a concrete question, flip requires_human,
    move to REVIEW, and bump escalation_count. Replaces the bare-flag stall flip.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                """SELECT status, escalation_count
                   FROM crm_tasks
                   WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s""",
                (task_id, tenant_id),
            )
            row = cur.fetchone()
            if not row:
                return False
            prev_status = row["status"]
            prev_escalation = row.get("escalation_count") or 0
            new_status = "REVIEW" if prev_status not in ("DONE", "CANCELED") else prev_status
            cur.execute(
                """UPDATE crm_tasks
                   SET question_for_operator = %s,
                       requires_human = TRUE,
                       status = %s,
                       escalation_count = %s,
                       updated_at = NOW()
                   WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s""",
                (question, new_status, prev_escalation + 1, task_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            if ok:
                # Always record the ask — even if status didn't change (re-ask
                # on an already-REVIEW thread still needs an audit trail and
                # drives the planner_override_rate metric).
                _record_transition(
                    cur,
                    task_id,
                    prev_status,
                    new_status,
                    changed_by=by,
                    reason=question,
                    metadata={"kind": "ask", "question": question},
                    tenant_id=tenant_id,
                )
            conn.commit()
            if ok:
                _safe_audit(
                    "ask_operator",
                    "task",
                    task_id,
                    details={"question": question, "by": by},
                )
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to set_question on %s: %s", task_id, e)
            return False


# ─────────────────────────────────────────────────────────────────────────────
# Session goals — long-running operator objectives backed by a crm_task row.
# A session goal is a crm_task with the `session_goal` tag. Workspace-scoped
# goals carry only that tag; agent-scoped goals also carry `agent:<agent_id>`.
# Structured payload (success criteria, evidence, completion note) lives in
# the `session_goal_meta` JSONB column added in migration 065.
# ─────────────────────────────────────────────────────────────────────────────

SESSION_GOAL_TAG = "session_goal"


def _agent_scope_tag(agent_id: str) -> str:
    return f"agent:{agent_id}"


def get_active_session_goal(
    tenant_id: str = DEFAULT_TENANT,
    agent_id: str = "",
) -> dict[str, Any] | None:
    """Return the active session goal for a tenant, optionally agent-scoped.

    With ``agent_id`` set, returns the most recent active goal carrying the
    ``agent:<agent_id>`` tag. Without it, returns the most recent active goal
    that has *no* ``agent:*`` tag (workspace scope). "Active" = status NOT IN
    ('DONE', 'CANCELED'). Returns the row dict (with ``session_goal_meta``
    inlined) or None.
    """
    required_tags: list[str] = [SESSION_GOAL_TAG]
    if agent_id:
        required_tags.append(_agent_scope_tag(agent_id))
        scope_clause = ""
    else:
        # Workspace lookup: exclude any row that carries an agent:* tag so
        # agent-scoped goals don't leak into the workspace bucket.
        # %% escapes psycopg2's parameter substitution.
        scope_clause = "AND NOT EXISTS (SELECT 1 FROM unnest(tags) AS t WHERE t LIKE 'agent:%%') "
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            f"""
            SELECT * FROM crm_tasks
            WHERE deleted_at IS NULL
              AND tenant_id = %s
              AND tags @> %s
              AND status NOT IN ('DONE', 'CANCELED')
              {scope_clause}
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (tenant_id, required_tags),
        )
        row = cur.fetchone()
        return dict(row) if row else None


def create_session_goal(
    tenant_id: str = DEFAULT_TENANT,
    *,
    objective: str,
    success_criteria: list[str],
    agent_id: str = "",
    created_by_agent: str = "operator",
    metric_targets: list[dict[str, Any]] | None = None,
    alignment_target: str = ">=0.7",
) -> str | None:
    """Create a session-goal crm_task. Returns task UUID.

    The unified v2 model stores manifest-seeded ``metric_targets`` plus
    typed evidence in ``session_goal_meta`` JSONB. Tasks are tagged
    ``[session_goal, agent:<agent_id>, thread]`` so the thread pool +
    forward planner pick them up automatically.

    Refuses (ValueError) when the benchmark sandbox is active: goal tasks
    are operator-facing escalations (``requires_human``, picked up by the
    thread pool and briefings), so a benchmark run must never create one.
    ValueError is the session-goal machinery's established refusal channel
    — the goal tool handler converts it to a structured tool error.
    """
    if benchmark_sandbox_active():
        raise ValueError(f"{SANDBOX_DENIAL_PREFIX} create_session_goal writes are disabled")
    tags = [SESSION_GOAL_TAG, "thread"]
    if agent_id:
        tags.append(_agent_scope_tag(agent_id))
    title = (objective or "").strip()[:100] or "Session goal"
    initial_meta = {
        "objective": (objective or "").strip(),
        "success_criteria": list(success_criteria or []),
        "metric_targets": list(metric_targets or []),
        "evidence": [],
        "completion_note": "",
        "alignment_target": alignment_target,
    }
    task_id = str(uuid.uuid4())
    sla_deadline = _compute_sla_deadline("high")
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                """
                INSERT INTO crm_tasks (id, title, body, status, priority, tags,
                                       created_by_agent, assigned_to_agent,
                                       sla_deadline_at, requires_human, objective,
                                       session_goal_meta, tenant_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                """,
                (
                    task_id,
                    title,
                    "",
                    "TODO",
                    "high",
                    tags,
                    created_by_agent,
                    agent_id or "main",
                    sla_deadline,
                    False,
                    objective,
                    json.dumps(initial_meta),
                    tenant_id,
                ),
            )
            _record_transition(
                cur,
                task_id,
                None,
                "TODO",
                changed_by=created_by_agent,
                reason="Session goal created",
                tenant_id=tenant_id,
            )
            conn.commit()
            _safe_audit(
                "create",
                "session_goal",
                task_id,
                details={
                    "objective": objective,
                    "agent_id": agent_id,
                    "tenant_id": tenant_id,
                },
            )
            return task_id
        except Exception as e:
            conn.rollback()
            logger.error("Failed to create session goal: %s", e)
            return None


def update_session_goal_meta(
    task_id: str,
    meta: dict[str, Any],
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Replace the session_goal_meta JSONB blob on a task."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                """UPDATE crm_tasks
                   SET session_goal_meta = %s::jsonb,
                       updated_at = NOW()
                   WHERE id = %s
                     AND deleted_at IS NULL
                     AND tenant_id = %s
                     AND %s = ANY(tags)""",
                (json.dumps(meta), task_id, tenant_id, SESSION_GOAL_TAG),
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to update session_goal_meta on %s: %s", task_id, e)
            return False


def add_session_goal_evidence(
    task_id: str,
    *,
    kind: str,
    summary: str,
    reference: str = "",
    valid: bool = True,
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Append an evidence item to the session_goal_meta.evidence list."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                """SELECT session_goal_meta FROM crm_tasks
                   WHERE id = %s AND deleted_at IS NULL
                     AND tenant_id = %s AND %s = ANY(tags)""",
                (task_id, tenant_id, SESSION_GOAL_TAG),
            )
            row = cur.fetchone()
            if not row:
                return False
            meta = dict(
                row.get("session_goal_meta")
                or {
                    "success_criteria": [],
                    "evidence": [],
                    "completion_note": "",
                }
            )
            evidence_list = list(meta.get("evidence") or [])
            evidence_list.append(
                {
                    "kind": kind,
                    "summary": summary,
                    "reference": reference,
                    "recorded_at": datetime.now(UTC).isoformat(),
                    "valid": bool(valid),
                }
            )
            meta["evidence"] = evidence_list
            cur.execute(
                """UPDATE crm_tasks
                   SET session_goal_meta = %s::jsonb,
                       updated_at = NOW()
                   WHERE id = %s
                     AND deleted_at IS NULL
                     AND tenant_id = %s""",
                (json.dumps(meta), task_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to add session goal evidence on %s: %s", task_id, e)
            return False


def run_step_exists(run_id: str, step_number: int, tenant_id: str = DEFAULT_TENANT) -> bool:
    """Return True iff ``agent_run_steps`` has a row for (run_id, step_number)
    belonging to a run owned by ``tenant_id``.

    Backs `tool_output` evidence validation in ``session_goal.validate_evidence``
    — confirms a claimed ``run_id:step_index`` reference points at real run
    telemetry for THIS tenant, rather than a fabricated one or a step under
    another tenant's run. ``agent_run_steps`` carries no tenant column, so we
    join ``agent_runs`` (which does) and filter there.
    """
    if not run_id:
        return False
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT 1
            FROM agent_run_steps s
            JOIN agent_runs r ON r.id = s.run_id
            WHERE s.run_id = %s AND s.step_number = %s AND r.tenant_id = %s
            LIMIT 1
            """,
            (run_id, step_number, tenant_id),
        )
        return cur.fetchone() is not None


def benchmark_result_exists(result_id: int, tenant_id: str = DEFAULT_TENANT) -> bool:
    """Return True iff ``benchmark_results`` has a row with this id owned by
    ``tenant_id``.

    Backs `benchmark_run` evidence validation in ``session_goal.validate_evidence``.
    """
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT 1 FROM benchmark_results WHERE id = %s AND tenant_id = %s LIMIT 1",
            (result_id, tenant_id),
        )
        return cur.fetchone() is not None


def complete_session_goal(
    task_id: str,
    completion_note: str,
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Mark a session-goal task DONE and persist the completion note in meta.

    Caller is responsible for verifying the completion guard (structured
    evidence) before calling this — the DAL trusts the caller. The status
    transition still flows through CRM history.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                """SELECT status, session_goal_meta FROM crm_tasks
                   WHERE id = %s AND deleted_at IS NULL
                     AND tenant_id = %s AND %s = ANY(tags)""",
                (task_id, tenant_id, SESSION_GOAL_TAG),
            )
            row = cur.fetchone()
            if not row:
                return False
            current_status = row["status"]
            meta = dict(
                row.get("session_goal_meta")
                or {
                    "success_criteria": [],
                    "evidence": [],
                    "completion_note": "",
                }
            )
            meta["completion_note"] = completion_note
            cur.execute(
                """UPDATE crm_tasks
                   SET status = 'DONE',
                       resolved_at = NOW(),
                       resolution = %s,
                       session_goal_meta = %s::jsonb,
                       updated_at = NOW()
                   WHERE id = %s
                     AND deleted_at IS NULL
                     AND tenant_id = %s""",
                (completion_note[:500], json.dumps(meta), task_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            if ok and current_status != "DONE":
                _record_transition(
                    cur,
                    task_id,
                    current_status,
                    "DONE",
                    changed_by="operator",
                    reason=completion_note,
                    tenant_id=tenant_id,
                )
            conn.commit()
            if ok:
                _safe_audit(
                    "complete",
                    "session_goal",
                    task_id,
                    details={"note": completion_note},
                )
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to complete session goal %s: %s", task_id, e)
            return False


# ─── v2 unified model: manifest-seeded goals + in-place edits ──────


def get_or_create_agent_goal(
    tenant_id: str = DEFAULT_TENANT,
    *,
    agent_id: str,
    manifest: dict[str, Any],
) -> dict[str, Any] | None:
    """Return the agent's persistent goal task, seeding from manifest if missing.

    Idempotent: if a goal task already exists for ``(tenant_id, agent_id)``,
    returns it. Otherwise creates one with ``metric_targets`` derived from
    the manifest's ``goals:`` block, plus a placeholder objective the
    operator can edit. Returns the row dict or None on error.
    """
    if not agent_id:
        raise ValueError("agent_id required for unified per-agent goal")
    existing = get_active_session_goal(tenant_id=tenant_id, agent_id=agent_id)
    if existing:
        return existing

    # Engine-side behavior reached through the sanctioned crm.hooks seam so the
    # DAL stays import-clean of the engine (see robothor/crm/hooks.py).
    specs = hooks.parse_goals_from_manifest(manifest or {})
    metric_targets = [
        {
            "id": s.id,
            "category": s.category,
            "metric": s.metric,
            "target": s.target,
            "weight": s.weight,
            "window_days": s.window_days,
            "extras": dict(s.extras),
        }
        for s in specs
    ]
    objective = f"(seeded from manifest — operator: edit with `robothor goal --agent {agent_id} edit-objective`)"
    success_criteria = [
        f"Meet target on '{s.id}' ({s.metric} {s.target}) over {s.window_days}d window."
        for s in specs
    ] or ["Operator: define what 'doing the job' means for this agent."]

    task_id = create_session_goal(
        tenant_id=tenant_id,
        objective=objective,
        success_criteria=success_criteria,
        agent_id=agent_id,
        metric_targets=metric_targets,
    )
    if not task_id:
        return None
    return get_active_session_goal(tenant_id=tenant_id, agent_id=agent_id)


def _load_goal_meta(task_id: str, tenant_id: str) -> tuple[dict[str, Any], str | None] | None:
    """Internal helper: load (meta, objective_column) for an agent goal task."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """SELECT objective, session_goal_meta FROM crm_tasks
               WHERE id = %s AND deleted_at IS NULL
                 AND tenant_id = %s AND %s = ANY(tags)""",
            (task_id, tenant_id, SESSION_GOAL_TAG),
        )
        row = cur.fetchone()
        if not row:
            return None
        meta = dict(row.get("session_goal_meta") or {})
        return meta, row.get("objective")


def update_goal_objective(
    task_id: str,
    objective: str,
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Edit the goal's objective in place — both the column and the meta blob.

    Persists the new text to the canonical ``objective`` column on
    ``crm_tasks`` (so the thread pool / planner see it) AND to the
    ``session_goal_meta.objective`` field (so the goal payload stays
    self-consistent).
    """
    loaded = _load_goal_meta(task_id, tenant_id)
    if loaded is None:
        return False
    meta, _ = loaded
    meta["objective"] = (objective or "").strip()
    new_title = meta["objective"][:100] or "Session goal"
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                """UPDATE crm_tasks
                   SET objective = %s,
                       title = %s,
                       session_goal_meta = %s::jsonb,
                       updated_at = NOW()
                   WHERE id = %s AND deleted_at IS NULL
                     AND tenant_id = %s AND %s = ANY(tags)""",
                (
                    meta["objective"],
                    new_title,
                    json.dumps(meta),
                    task_id,
                    tenant_id,
                    SESSION_GOAL_TAG,
                ),
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to update goal objective on %s: %s", task_id, e)
            return False


def update_goal_criteria(
    task_id: str,
    success_criteria: list[str],
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Replace the success_criteria list in place."""
    loaded = _load_goal_meta(task_id, tenant_id)
    if loaded is None:
        return False
    meta, _ = loaded
    meta["success_criteria"] = [str(c).strip() for c in (success_criteria or []) if str(c).strip()]
    return update_session_goal_meta(task_id=task_id, meta=meta, tenant_id=tenant_id)


def add_goal_metric_target(
    task_id: str,
    metric_target: dict[str, Any],
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Append (or replace by id) a metric target on the goal."""
    loaded = _load_goal_meta(task_id, tenant_id)
    if loaded is None:
        return False
    meta, _ = loaded
    targets = list(meta.get("metric_targets") or [])
    new_id = str(metric_target.get("id") or "").strip()
    if not new_id:
        raise ValueError("metric_target requires an `id`")
    # Replace existing entry with the same id, else append.
    targets = [t for t in targets if str(t.get("id")) != new_id]
    targets.append(dict(metric_target))
    meta["metric_targets"] = targets
    return update_session_goal_meta(task_id=task_id, meta=meta, tenant_id=tenant_id)


def remove_goal_metric_target(
    task_id: str,
    target_id: str,
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Remove a metric target by id."""
    loaded = _load_goal_meta(task_id, tenant_id)
    if loaded is None:
        return False
    meta, _ = loaded
    targets = [t for t in (meta.get("metric_targets") or []) if str(t.get("id")) != target_id]
    meta["metric_targets"] = targets
    return update_session_goal_meta(task_id=task_id, meta=meta, tenant_id=tenant_id)


def resurface_due_followups(tenant_id: str = DEFAULT_TENANT) -> list[str]:
    """Clear follow_up_at on tasks whose snooze time has passed, emitting ``task.due``.

    For each task where ``follow_up_at <= NOW()`` AND status is still
    actionable (TODO/IN_PROGRESS/REVIEW), publish ``task.due`` on the ``crm``
    stream, clear ``follow_up_at`` and write a history row attributing the
    resurface to ``system:follow_up``. The task then flows back into the
    normal thread pool / drain queue.

    The cleared column is the record that the event fired, so each
    ``(task, follow_up_at)`` emits once, across ticks, replicas (the rows are
    locked) and restarts; setting a new ``follow_up_at`` arms the task again.
    A publish the bus did not take leaves that task, and every task after it
    in this tick, armed for the next tick: one refused publish per tick.

    Called every minute by the daemon watchdog and at the start of every
    scout beat and drain cycle.

    Returns the list of task ids that were resurfaced.
    """
    from robothor.events import bus

    resurfaced: list[str] = []
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                """
                SELECT id::text AS id, status, follow_up_at, tags, assigned_to_agent,
                       person_id::text AS person_id, company_id::text AS company_id
                FROM crm_tasks
                WHERE tenant_id = %s
                  AND deleted_at IS NULL
                  AND status IN ('TODO', 'IN_PROGRESS', 'REVIEW')
                  AND follow_up_at IS NOT NULL
                  AND follow_up_at <= NOW()
                FOR UPDATE SKIP LOCKED
                """,
                (tenant_id,),
            )
            rows = cur.fetchall()
            fired: list[dict[str, Any]] = []
            for r in rows:
                msg_id = bus.publish(
                    "crm",
                    "task.due",
                    {
                        "task_id": r["id"],
                        "tags": list(r.get("tags") or []),
                        "assigned_to_agent": r.get("assigned_to_agent"),
                        "person_id": r.get("person_id"),
                        "company_id": r.get("company_id"),
                        "follow_up_at": r["follow_up_at"].isoformat(),
                    },
                    source="crm_dal",
                    actor="system:follow_up",
                    tenant_id=tenant_id,
                )
                if msg_id is None and bus.EVENT_BUS_ENABLED:
                    # The bus refused it (Redis down): every later publish is
                    # another connection attempt made under these row locks.
                    # Stop here; the rest stay armed for the next tick.
                    break
                fired.append(r)
            if not fired:
                conn.commit()
                return []

            ids = [r["id"] for r in fired]
            # Clear follow_up_at in bulk. Cast to uuid[] so psycopg doesn't
            # compare uuid against text.
            cur.execute(
                """
                UPDATE crm_tasks
                SET follow_up_at = NULL
                WHERE id = ANY(%s::uuid[]) AND tenant_id = %s
                """,
                (ids, tenant_id),
            )
            # Record one history row per resurfaced task for provenance.
            # to_status is NOT NULL on crm_task_history — resurface isn't a
            # status change, so we echo the current status as both from/to.
            for r in fired:
                _record_transition(
                    cur,
                    r["id"],
                    r["status"],
                    r["status"],
                    changed_by="system:follow_up",
                    reason=f"resurfaced from follow_up_at={r['follow_up_at'].isoformat()}",
                    tenant_id=tenant_id,
                )
                resurfaced.append(str(r["id"]))
            conn.commit()
            return resurfaced
        except Exception as e:
            conn.rollback()
            logger.error("resurface_due_followups failed: %s", e)
            return []


def delete_task(task_id: str, tenant_id: str = DEFAULT_TENANT) -> bool:
    """Soft-delete a task."""
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE crm_tasks SET deleted_at = NOW(), updated_at = NOW() "
                "WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s",
                (task_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            if ok:
                _safe_audit("delete", "task", task_id)
                _publish_room_task(tenant_id, task_id)
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to delete task %s: %s", sanitize_log(task_id), e)
            return False


def list_agent_tasks(
    agent_id: str,
    include_unassigned: bool = False,
    status: str | None = None,
    exclude_resolved: bool = True,
    limit: int = 50,
    tenant_id: str = DEFAULT_TENANT,
    *,
    scope: DataScope | None = None,
) -> list[dict[str, Any]]:
    """Get an agent's task inbox, priority-ordered.

    ``scope``: filtering by ``agent_id`` alone is not row-ownership — a
    restricted caller's agent could be assigned a task linked to someone
    else's ``person_id``. Restricted scopes additionally get the "own data
    + shared" predicate (``person_id = scope.person_id OR person_id IS
    NULL``), same rule as ``list_tasks``/``get_task``.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        conditions = ["deleted_at IS NULL", "tenant_id = %s"]
        # Migration 126 is optional; this inbox is not. `task_gate` is the
        # pursuit predicate when 126 is applied and a constant TRUE when it is
        # not, probed once per process on this very cursor.
        conditions.append(task_gate(cur, "crm_tasks.id", "crm_tasks.tenant_id"))
        params: list[Any] = [tenant_id]
        if include_unassigned:
            conditions.append("(assigned_to_agent = %s OR assigned_to_agent IS NULL)")
            params.append(agent_id)
        else:
            conditions.append("assigned_to_agent = %s")
            params.append(agent_id)
        if status:
            conditions.append("status = %s")
            params.append(status)
        if exclude_resolved and not status:
            conditions.append("status != 'DONE'")
        if scope is not None and scope.restricted:
            conditions.append("(person_id = %s OR person_id IS NULL)")
            params.append(scope.person_id)
        params.append(limit)
        cur.execute(
            f"""SELECT * FROM crm_tasks
                WHERE {" AND ".join(conditions)}
                ORDER BY
                    CASE priority
                        WHEN 'urgent' THEN 0
                        WHEN 'high' THEN 1
                        WHEN 'normal' THEN 2
                        WHEN 'low' THEN 3
                        ELSE 4
                    END,
                    due_at ASC NULLS LAST,
                    created_at ASC
                LIMIT %s""",
            params,
        )
        return [task_to_dict(r) for r in cur.fetchall()]


def announce_resolved(
    task_id: str, resolution: str, resolved_by: str | None, tenant_id: str
) -> None:
    """Tell the ``crm`` stream a task was finished. Never fails the caller."""
    try:
        from robothor.events.bus import publish as publish_event

        publish_event(
            stream="crm",
            event_type="task.resolved",
            payload={"task_id": task_id, "resolution": resolution, "resolved_by": resolved_by},
            source="crm_dal",
            actor=resolved_by or "system",
            tenant_id=tenant_id,
        )
    except Exception:
        logger.warning("Failed to publish task.resolved event", exc_info=True)


def resolve_task(
    task_id: str,
    resolution: str,
    agent_id: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
    *,
    by_operator: bool = False,
) -> bool | dict[str, Any]:
    """Mark a task as DONE with a resolution summary.

    Returns dict with error if the task has requires_human=True and the caller
    is not the instance owner, ``"helm-user"``, or ``"main"``. ``by_operator``
    says the caller has verified a signed-in owner or admin of the tenant, who
    may resolve it too.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                "SELECT status, requires_human FROM crm_tasks WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s FOR UPDATE",
                (task_id, tenant_id),
            )
            row = cur.fetchone()
            from_status = row["status"] if row else None

            # Guard: can only resolve from IN_PROGRESS or REVIEW
            if from_status and from_status not in ("IN_PROGRESS", "REVIEW"):
                return {
                    "error": f"Cannot resolve from {from_status} — must be IN_PROGRESS or REVIEW first",
                    "id": task_id,
                }

            # Guard: requires_human tasks can only be resolved by the owner.
            # Accepts owner's first_name (legacy), "helm-user", "main", or the
            # operator's canonical first/full name from owner.yaml.
            if row and row.get("requires_human") and not by_operator:
                allowed: set[str] = {"helm-user", "main"}
                from robothor.owner_config import load_owner_config

                owner_cfg = load_owner_config()
                if owner_cfg is not None:
                    allowed.update(
                        x
                        for x in (
                            owner_cfg.first_name.lower(),
                            owner_cfg.last_name.lower(),
                            owner_cfg.full_name.lower(),
                            *owner_cfg.nicknames,
                        )
                        if x
                    )
                else:
                    allowed.add(os.environ.get("ROBOTHOR_OWNER_NAME", "owner").lower())

                if (agent_id or "").lower() not in allowed:
                    return {
                        "error": "Task requires human resolution — only the instance owner can resolve it",
                        "id": task_id,
                    }

            cur.execute(
                """UPDATE crm_tasks
                   SET status = 'DONE', resolved_at = NOW(), resolution = %s, updated_at = NOW()
                   WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s""",
                (resolution, task_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            if ok and from_status:
                _record_transition(
                    cur,
                    task_id,
                    from_status,
                    "DONE",
                    changed_by=agent_id or "system",
                    reason=resolution,
                    tenant_id=tenant_id,
                )
            conn.commit()
            if ok:
                _safe_audit(
                    "resolve",
                    "task",
                    task_id,
                    details={
                        "resolution": resolution,
                        "agent_id": agent_id,
                    },
                )
                announce_resolved(task_id, resolution, agent_id, tenant_id)
                _publish_room_task(tenant_id, task_id)
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to resolve task %s: %s", sanitize_log(task_id), e)
            return False


def approve_task(
    task_id: str,
    resolution: str,
    reviewer: str,
    tenant_id: str = DEFAULT_TENANT,
    expected_rev: int | None = None,
) -> bool | dict[str, Any]:
    """Approve a task in REVIEW status. Reviewer must differ from assignee.
    With ``expected_rev``, False when it changed since."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                "SELECT status, assigned_to_agent FROM crm_tasks WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s FOR UPDATE",
                (task_id, tenant_id),
            )
            row = cur.fetchone()
            if not row:
                return False
            if row["status"] != "REVIEW":
                return {"error": f"Task is in '{row['status']}', expected REVIEW"}
            if reviewer == row.get("assigned_to_agent"):
                return {"error": "Reviewer cannot be the same as the assignee"}
            if not resolution:
                return {"error": "Resolution is required for approval"}

            # escalation_count is the stall-depth counter set_question increments.
            # An operator approval is an answer to whatever the planner asked, so we
            # reset to 0 — future escalations on this thread should count from zero,
            # not inflate the lifetime tally.
            unchanged, rev = _unchanged_since(expected_rev)
            cur.execute(
                f"""UPDATE crm_tasks
                   SET status = 'DONE', resolved_at = NOW(), resolution = %s,
                       escalation_count = 0, updated_at = NOW()
                   WHERE id = %s AND tenant_id = %s{unchanged}""",
                (resolution, task_id, tenant_id, *rev),
            )
            if cur.rowcount == 0:
                conn.rollback()
                return False
            _record_transition(
                cur,
                task_id,
                "REVIEW",
                "DONE",
                changed_by=reviewer,
                reason=resolution,
                tenant_id=tenant_id,
            )
            conn.commit()
            _safe_audit("approve", "task", task_id, details={"reviewer": reviewer})
            _publish_room_task(tenant_id, task_id)

            # Send review_approved notification
            send_notification(
                from_agent=reviewer,
                to_agent=row.get("assigned_to_agent") or "",
                notification_type="review_approved",
                subject=f"Task approved: {task_id}",
                body=resolution,
                task_id=task_id,
                tenant_id=tenant_id,
            )
            return True
        except Exception as e:
            conn.rollback()
            logger.error("Failed to approve task %s: %s", sanitize_log(task_id), e)
            return False


def reject_task(
    task_id: str,
    reason: str,
    reviewer: str,
    change_requests: list[str] | None = None,
    tenant_id: str = DEFAULT_TENANT,
    expected_rev: int | None = None,
) -> bool | dict[str, Any]:
    """Reject a task in REVIEW status. Reverts to IN_PROGRESS. With
    ``expected_rev``, False when it changed since."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                "SELECT status, assigned_to_agent FROM crm_tasks WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s FOR UPDATE",
                (task_id, tenant_id),
            )
            row = cur.fetchone()
            if not row:
                return False
            if row["status"] != "REVIEW":
                return {"error": f"Task is in '{row['status']}', expected REVIEW"}
            if not reason:
                return {"error": "Reason is required for rejection"}

            # Rejection with change_requests is the operator answering — reset the
            # stall-depth counter for the same reason as approve_task. The
            # change_requests subtasks start their own escalation tallies from zero.
            unchanged, rev = _unchanged_since(expected_rev)
            cur.execute(
                f"""UPDATE crm_tasks
                   SET status = 'IN_PROGRESS', escalation_count = 0, updated_at = NOW()
                   WHERE id = %s AND tenant_id = %s{unchanged}""",
                (task_id, tenant_id, *rev),
            )
            if cur.rowcount == 0:
                conn.rollback()
                return False
            _record_transition(
                cur,
                task_id,
                "REVIEW",
                "IN_PROGRESS",
                changed_by=reviewer,
                reason=reason,
                metadata={"change_requests": change_requests} if change_requests else None,
                tenant_id=tenant_id,
            )

            # Create subtasks from change_requests
            if change_requests:
                for cr in change_requests:
                    subtask_id = str(uuid.uuid4())
                    cur.execute(
                        """INSERT INTO crm_tasks (id, title, body, status, parent_task_id,
                                                   assigned_to_agent, created_by_agent,
                                                   priority, tenant_id)
                           VALUES (%s, %s, %s, 'TODO', %s, %s, %s, 'high', %s)""",
                        (
                            subtask_id,
                            cr,
                            f"Change requested by {reviewer}",
                            task_id,
                            row.get("assigned_to_agent"),
                            reviewer,
                            tenant_id,
                        ),
                    )

            conn.commit()
            _safe_audit("reject", "task", task_id, details={"reviewer": reviewer, "reason": reason})
            _publish_room_task(tenant_id, task_id)

            # Send review_rejected notification
            send_notification(
                from_agent=reviewer,
                to_agent=row.get("assigned_to_agent") or "",
                notification_type="review_rejected",
                subject=f"Task rejected: {task_id}",
                body=reason,
                task_id=task_id,
                metadata={"change_requests": change_requests} if change_requests else {},
                tenant_id=tenant_id,
            )
            return True
        except Exception as e:
            conn.rollback()
            logger.error("Failed to reject task %s: %s", sanitize_log(task_id), e)
            return False


def answer_question(
    task_id: str,
    answer: str,
    by: str,
    advance_to: str | None = None,
    channel: str = "helm",
    tenant_id: str = DEFAULT_TENANT,
    *,
    only_if_waiting: bool = False,
) -> bool | dict[str, Any]:
    """The operator answered a planner-set question.

    In a single transaction: clears ``question_for_operator``,
    ``requires_human``, resets ``escalation_count`` to 0, sets
    ``question_resolved_at`` / ``_by``, and
    optionally advances the task status (``advance_to`` must satisfy
    ``VALID_TRANSITIONS`` for the current status). Records one history row
    with ``metadata={"kind": "answer", "answer": ..., "channel": ..., "advance_to": ...}``.

    Returns (mirrors ``reject_task`` / ``update_task`` so the bridge can map
    the result to the right HTTP status):
      - ``True`` on success.
      - ``False`` if the task is missing (→ 404).
      - ``{"error": reason}`` if ``advance_to`` is not a valid transition from
        the current status (→ 422, matching reject_task / update_task): the
        task exists, so 404 is reserved for a genuinely missing task.

    ``only_if_waiting`` refuses (the error dict) a task that no longer waits on
    a person, so the second of two people answering at once changes nothing.

    Sends a ``question_answered`` notification to the assigned agent so the
    next heartbeat picks it up.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                """SELECT status, assigned_to_agent, escalation_count, requires_human
                   FROM crm_tasks
                   WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s FOR UPDATE""",
                (task_id, tenant_id),
            )
            row = cur.fetchone()
            if not row:
                return False
            if only_if_waiting and not row.get("requires_human"):
                return {"error": "Already answered: this task no longer waits on a person"}
            current_status = row["status"]
            prev_escalation = row.get("escalation_count") or 0

            target_status = current_status
            if advance_to and advance_to != current_status:
                # The answer text doubles as the transition resolution (e.g. a
                # REVIEW -> DONE advance requires a non-empty resolution). The
                # bridge enforces a non-empty answer (422) before calling us, so
                # this is always satisfied on the HTTP path.
                ok_t, reason = _validate_transition(current_status, advance_to, answer)
                if not ok_t:
                    logger.warning(
                        "answer_question: invalid transition %s -> %s on %s (%s)",
                        current_status,
                        advance_to,
                        sanitize_log(task_id),
                        sanitize_log(str(reason)),
                    )
                    # The task exists; the requested transition is invalid.
                    # Return an error dict (→ 422) rather than False (→ 404) so
                    # the client can tell a bad transition from a missing task.
                    return {
                        "error": reason or f"Invalid transition {current_status} -> {advance_to}"
                    }
                target_status = advance_to

            cur.execute(
                """UPDATE crm_tasks
                   SET question_for_operator = NULL,
                       requires_human = FALSE,
                       escalation_count = 0,
                       question_resolved_at = NOW(),
                       question_resolved_by = %s,
                       status = %s,
                       updated_at = NOW()
                   WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s""",
                (by, target_status, task_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0

            if ok:
                _record_transition(
                    cur,
                    task_id,
                    current_status,
                    target_status,
                    changed_by=by,
                    reason=answer,
                    metadata={
                        "kind": "answer",
                        "answer": answer,
                        "channel": channel,
                        "advance_to": target_status if advance_to else None,
                        "escalation_count_was": prev_escalation,
                    },
                    tenant_id=tenant_id,
                )
            conn.commit()
            if ok:
                _publish_room_task(tenant_id, task_id)
                _safe_audit(
                    "answer_question",
                    "task",
                    task_id,
                    details={
                        "by": by,
                        "channel": channel,
                        "advance_to": advance_to,
                    },
                )
                # Tell the assigned agent the question was answered so the
                # next heartbeat can pick up the thread. Skip when the task has
                # no assignee — an empty to_agent is a notification nobody reads.
                assigned_agent = row.get("assigned_to_agent")
                if assigned_agent:
                    # Use "info" — an allowed notification_type per the
                    # crm_agent_notifications check constraint. ("question_answered"
                    # is not in the allowlist and would raise a constraint
                    # violation, silently dropping the notification.) The subject
                    # and metadata carry the "answered" semantics.
                    send_notification(
                        from_agent=by,
                        to_agent=assigned_agent,
                        notification_type="info",
                        subject=f"Question answered: {task_id}",
                        body=answer,
                        task_id=task_id,
                        metadata={
                            "event": "question_answered",
                            "channel": channel,
                            "advance_to": advance_to,
                        },
                        tenant_id=tenant_id,
                    )
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to answer question on %s: %s", sanitize_log(task_id), e)
            return False


def append_task_history(
    task_id: str,
    from_status: str | None,
    to_status: str,
    changed_by: str | None = None,
    reason: str | None = None,
    metadata: dict[str, Any] | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Append a single audit row to ``crm_task_history`` with its own transaction.

    Public wrapper around the module-internal ``_record_transition`` helper.
    Callers that already hold a cursor inside a transaction (``approve_task``,
    ``set_question``, etc.) keep using ``_record_transition`` directly so all
    their writes commit atomically. Callers that need a one-shot history row
    after another successful operation (e.g. Phase-3 todo promotion) use this
    public helper to get its own connection + commit. Never raises — returns
    False on failure so observability/audit paths can't break the lifecycle.
    """
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            _record_transition(
                cur=cur,
                task_id=task_id,
                from_status=from_status,
                to_status=to_status,
                changed_by=changed_by,
                reason=reason,
                metadata=metadata,
                tenant_id=tenant_id,
            )
            conn.commit()
            return True
    except Exception as e:
        logger.warning("append_task_history failed for %s: %s", task_id, e)
        return False


def get_task_history(
    task_id: str, limit: int = 50, tenant_id: str = DEFAULT_TENANT
) -> list[dict[str, Any]]:
    """Get transition history for a task, most recent first."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """SELECT * FROM crm_task_history
               WHERE task_id = %s AND tenant_id = %s
               ORDER BY created_at DESC
               LIMIT %s""",
            (task_id, tenant_id, limit),
        )
        return [history_to_dict(r) for r in cur.fetchall()]


# ─── Conversations ───────────────────────────────────────────────────────

# What a restricted session may see of crm_conversations: its own person's
# rows, and org-general ones. A conversation with no person is org-general
# only when it names no company either: a company's ticket is not the whole
# tenant's.
_CONVO_OWN_ROW_CLAUSE = (
    " AND (c.person_id = %s OR (c.person_id IS NULL"
    " AND NOT (COALESCE(c.additional_attributes, '{}'::jsonb) ? 'companyId')))"
)


def _conversation_visible(row: dict[str, Any], scope: DataScope | None) -> bool:
    """Whether ``scope`` may see this conversation row (the clause above, in Python)."""
    if scope is None or not scope.restricted:
        return True
    person = row.get("person_id")
    if person is not None:
        return str(person) == str(scope.person_id)
    attrs = row.get("additional_attributes")
    return not (isinstance(attrs, dict) and "companyId" in attrs)


def list_conversations(
    status: str = "open",
    page: int = 1,
    page_size: int = 25,
    tenant_id: str = DEFAULT_TENANT,
    *,
    scope: DataScope | None = None,
) -> list[dict[str, Any]]:
    """List conversations by status with pagination.

    ``scope``: restricted callers only see conversations linked to their own
    ``person_id`` or unlinked (org-general, ``person_id IS NULL``) conversations.
    """
    offset = (page - 1) * page_size
    own_row_clause = ""
    params: tuple[Any, ...] = (status, tenant_id)
    if scope is not None and scope.restricted:
        own_row_clause = _CONVO_OWN_ROW_CLAUSE
        params = (*params, scope.person_id)
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            f"""
            SELECT c.*,
                   COALESCE(p.first_name || ' ' || p.last_name, '') AS person_name
            FROM crm_conversations c
            LEFT JOIN crm_people p ON p.id = c.person_id
            WHERE c.status = %s AND c.tenant_id = %s{own_row_clause}
            ORDER BY c.last_activity_at DESC NULLS LAST
            LIMIT %s OFFSET %s
        """,
            (*params, page_size, offset),
        )
        return [conversation_to_dict(r) for r in cur.fetchall()]


def get_conversation(
    conversation_id: int,
    tenant_id: str = DEFAULT_TENANT,
    *,
    scope: DataScope | None = None,
) -> dict[str, Any] | None:
    """Get a conversation by ID.

    ``scope``: restricted callers only see conversations linked to their own
    ``person_id`` or unlinked (org-general, ``person_id IS NULL``) conversations.
    """
    own_row_clause = ""
    params: tuple[Any, ...] = (conversation_id, tenant_id)
    if scope is not None and scope.restricted:
        own_row_clause = _CONVO_OWN_ROW_CLAUSE
        params = (*params, scope.person_id)
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            f"""
            SELECT c.*,
                   COALESCE(p.first_name || ' ' || p.last_name, '') AS person_name
            FROM crm_conversations c
            LEFT JOIN crm_people p ON p.id = c.person_id
            WHERE c.id = %s AND c.tenant_id = %s{own_row_clause}
        """,
            params,
        )
        row = cur.fetchone()
        return conversation_to_dict(row) if row else None


def list_messages(
    conversation_id: int,
    tenant_id: str = DEFAULT_TENANT,
    *,
    scope: DataScope | None = None,
) -> list[dict[str, Any]] | dict[str, Any]:
    """List all messages in a conversation.

    ``scope``: a bare ``conversationId`` with no ownership check is an IDOR
    — a restricted caller could enumerate ids and read any conversation's
    messages. When restricted, the conversation's ``person_id`` linkage is
    checked FIRST (same "own data + shared" rule as
    ``list_conversations``/``get_conversation``: own person, or unlinked/
    ``person_id IS NULL`` conversations, are readable). A mismatch returns
    ``{"error": ...}`` instead of messages — fail closed, don't silently
    return an empty list that could be confused with "no messages".
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        if scope is not None and scope.restricted:
            cur.execute(
                "SELECT person_id, additional_attributes FROM crm_conversations "
                "WHERE id = %s AND tenant_id = %s",
                (conversation_id, tenant_id),
            )
            convo = cur.fetchone()
            if convo is not None and not _conversation_visible(convo, scope):
                return {"error": "Access denied — conversation not linked to your record"}
        cur.execute(
            """
            SELECT * FROM crm_messages
            WHERE conversation_id = %s AND tenant_id = %s
            ORDER BY created_at ASC
        """,
            (conversation_id, tenant_id),
        )
        return [dict(r) for r in cur.fetchall()]


def send_message(
    conversation_id: int,
    content: str,
    message_type: str = "outgoing",
    private: bool = False,
    tenant_id: str = DEFAULT_TENANT,
    *,
    sender_type: str | None = None,
    sender_name: str | None = None,
    external_id: str | None = None,
    scope: DataScope | None = None,
) -> dict[str, Any] | None:
    """Create a message in a conversation of this tenant.

    ``message_type`` is the direction (``incoming`` / ``outgoing``);
    ``sender_type`` and ``sender_name`` say who wrote it (an agent, the
    contact). ``external_id`` is the message's id in the outside system: a
    second call with the same id in the same conversation returns the first
    message with ``created: False`` and writes nothing. The ids are kept on
    the conversation (``additional_attributes.messageRefs``), whose row lock
    serializes concurrent sends. Returns the message row plus ``created``,
    or ``None`` when the conversation is not in this tenant, ``scope`` may not
    see it (the ``list_messages`` rule), or the write fails.
    """
    external_id = (external_id or "").strip() or None
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                "SELECT person_id, additional_attributes FROM crm_conversations "
                "WHERE id = %s AND tenant_id = %s FOR UPDATE",
                (conversation_id, tenant_id),
            )
            convo = cur.fetchone()
            if convo is None or not _conversation_visible(convo, scope):
                # Nothing written: commit only ends the transaction and its lock.
                conn.commit()
                logger.warning(
                    "send_message: conversation %s not found or not visible to this session",
                    sanitize_log(conversation_id),
                )
                return None
            if external_id is not None:
                refs = (convo.get("additional_attributes") or {}).get("messageRefs") or {}
                if external_id in refs:
                    cur.execute(
                        "SELECT * FROM crm_messages WHERE id = %s AND tenant_id = %s",
                        (refs[external_id], tenant_id),
                    )
                    existing = cur.fetchone()
                    if existing:
                        conn.commit()
                        return {**dict(existing), "created": False}
            # `id` is deliberately NOT supplied: crm_messages.id is an INTEGER
            # with a sequence default. Passing str(uuid.uuid4()) raised on every
            # call, the exception was swallowed, and callers got HTTP 200 — the
            # table received no rows between 2026-04-08 and 2026-08-22. The
            # bridge's own DAL (crm/bridge/crm_dal.py) has always omitted it.
            cur.execute(
                """
                INSERT INTO crm_messages (conversation_id, content, message_type, private,
                                          sender_type, sender_name, tenant_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *
            """,
                (
                    conversation_id,
                    content,
                    message_type,
                    private,
                    sender_type,
                    sender_name,
                    tenant_id,
                ),
            )
            msg = cur.fetchone()

            # Update conversation counters, and record the outside id.
            ref_patch = (
                json.dumps({external_id: msg["id"]}) if msg and external_id is not None else "{}"
            )
            cur.execute(
                """
                UPDATE crm_conversations
                SET messages_count = messages_count + 1,
                    last_activity_at = NOW(),
                    updated_at = NOW(),
                    additional_attributes = CASE WHEN %s::jsonb = '{}'::jsonb
                        THEN additional_attributes
                        ELSE jsonb_set(
                            COALESCE(additional_attributes, '{}'::jsonb),
                            '{messageRefs}',
                            COALESCE(additional_attributes->'messageRefs', '{}'::jsonb)
                                || %s::jsonb)
                        END
                WHERE id = %s AND tenant_id = %s
            """,
                (ref_patch, ref_patch, conversation_id, tenant_id),
            )
            conn.commit()
            _safe_audit(
                "create",
                "message",
                str(msg["id"]) if msg else None,
                details={"conversation_id": conversation_id, "type": message_type},
            )
            return {**dict(msg), "created": True} if msg else None
        except Exception as e:
            conn.rollback()
            logger.error("Failed to send message: %s", e)
            return None


def toggle_conversation_status(
    conversation_id: int, status: str, tenant_id: str = DEFAULT_TENANT
) -> bool:
    """Update conversation status (open/resolved/pending/snoozed)."""
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE crm_conversations SET status = %s, updated_at = NOW() WHERE id = %s AND tenant_id = %s",
                (status, conversation_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            if ok:
                _safe_audit(
                    "update", "conversation", str(conversation_id), details={"status": status}
                )
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to toggle conversation %s: %s", sanitize_log(conversation_id), e)
            return False


# ─── Routines ────────────────────────────────────────────────────────────


def _compute_next_run(cron_expr: str, tz_name: str = "America/New_York") -> datetime | None:
    """Compute next run time from a cron expression."""
    try:
        import pytz  # type: ignore[import-untyped,unused-ignore]
        from croniter import croniter  # type: ignore[import-untyped,unused-ignore]

        tz = pytz.timezone(tz_name)
        now = datetime.now(tz)
        cron = croniter(cron_expr, now)
        next_dt: datetime = cron.get_next(datetime)
        return next_dt.astimezone(UTC)
    except Exception as e:
        logger.warning("Failed to compute next_run for '%s': %s", cron_expr, e)
        return None


def create_routine(
    title: str,
    cron_expr: str,
    body: str | None = None,
    tz: str = "America/New_York",
    assigned_to_agent: str | None = None,
    priority: str = "normal",
    tags: list[str] | None = None,
    person_id: str | None = None,
    company_id: str | None = None,
    created_by: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> str | None:
    """Create a routine. Returns routine UUID."""
    routine_id = str(uuid.uuid4())
    next_run = _compute_next_run(cron_expr, tz)
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """INSERT INTO crm_routines
                   (id, title, body, cron_expr, timezone, assigned_to_agent,
                    priority, tags, person_id, company_id, created_by, next_run_at, tenant_id)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    routine_id,
                    title,
                    body,
                    cron_expr,
                    tz,
                    assigned_to_agent,
                    priority,
                    tags or [],
                    person_id,
                    company_id,
                    created_by,
                    next_run,
                    tenant_id,
                ),
            )
            conn.commit()
            _safe_audit(
                "create", "routine", routine_id, details={"title": title, "cron": cron_expr}
            )
            return routine_id
        except Exception as e:
            conn.rollback()
            logger.error("Failed to create routine: %s", e)
            return None


def list_routines(
    active_only: bool = True, limit: int = 50, tenant_id: str = DEFAULT_TENANT
) -> list[dict[str, Any]]:
    """List routines, optionally filtered to active only."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        conditions = ["deleted_at IS NULL", "tenant_id = %s"]
        params: list[Any] = [tenant_id]
        if active_only:
            conditions.append("active = TRUE")
        params.append(limit)
        cur.execute(
            f"SELECT * FROM crm_routines WHERE {' AND '.join(conditions)} "
            f"ORDER BY next_run_at ASC NULLS LAST LIMIT %s",
            params,
        )
        return [routine_to_dict(r) for r in cur.fetchall()]


def update_routine(routine_id: str, tenant_id: str = DEFAULT_TENANT, **fields: Any) -> bool:
    """Update a routine's fields."""
    col_map = {
        "title": "title",
        "body": "body",
        "cron_expr": "cron_expr",
        "timezone": "timezone",
        "assigned_to_agent": "assigned_to_agent",
        "priority": "priority",
        "active": "active",
        "person_id": "person_id",
        "company_id": "company_id",
    }
    sets: list[str] = []
    vals: list[Any] = []
    for key, col in col_map.items():
        if key in fields and fields[key] is not None:
            sets.append(f"{col} = %s")
            vals.append(fields[key])
    if "tags" in fields and fields["tags"] is not None:
        sets.append("tags = %s")
        vals.append(fields["tags"])
    if not sets:
        return False
    # Recompute next_run_at if cron_expr or timezone changed
    if "cron_expr" in fields or "timezone" in fields:
        cron = fields.get("cron_expr")
        tz = fields.get("timezone", "America/New_York")
        if cron:
            next_run = _compute_next_run(cron, tz)
            sets.append("next_run_at = %s")
            vals.append(next_run)
    sets.append("updated_at = NOW()")
    vals.extend([routine_id, tenant_id])
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                f"UPDATE crm_routines SET {', '.join(sets)} WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s",
                vals,
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to update routine %s: %s", sanitize_log(routine_id), e)
            return False


def delete_routine(routine_id: str, tenant_id: str = DEFAULT_TENANT) -> bool:
    """Soft-delete a routine."""
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE crm_routines SET deleted_at = NOW(), updated_at = NOW() "
                "WHERE id = %s AND deleted_at IS NULL AND tenant_id = %s",
                (routine_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to delete routine %s: %s", sanitize_log(routine_id), e)
            return False


def get_due_routines(tenant_id: str = DEFAULT_TENANT) -> list[dict[str, Any]]:
    """Get routines due for triggering (next_run_at <= NOW(), active, not deleted)."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """SELECT r.* FROM crm_routines r
               WHERE r.active = TRUE
                 AND r.deleted_at IS NULL
                 AND r.tenant_id = %s
                 AND r.next_run_at <= NOW()
                 AND NOT EXISTS (
                     SELECT 1 FROM crm_tasks t
                     WHERE t.title = r.title
                       AND t.created_by_agent = 'routine-trigger'
                       AND t.status IN ('TODO', 'IN_PROGRESS', 'REVIEW')
                       AND t.deleted_at IS NULL
                 )
               ORDER BY r.next_run_at ASC""",
            (tenant_id,),
        )
        return [routine_to_dict(r) for r in cur.fetchall()]


def advance_routine(routine_id: str) -> bool:
    """Advance a routine's next_run_at after triggering."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                "SELECT cron_expr, timezone FROM crm_routines WHERE id = %s",
                (routine_id,),
            )
            row = cur.fetchone()
            if not row:
                return False
            next_run = _compute_next_run(row["cron_expr"], row["timezone"] or "America/New_York")
            cur.execute(
                """UPDATE crm_routines
                   SET next_run_at = %s, last_run_at = NOW(), updated_at = NOW()
                   WHERE id = %s""",
                (next_run, routine_id),
            )
            conn.commit()
            _safe_audit(
                "update",
                "routine",
                routine_id,
                details={"action": "advance", "next_run_at": str(next_run)},
            )
            return True
        except Exception as e:
            conn.rollback()
            logger.error("Failed to advance routine %s: %s", routine_id, e)
            return False


# ─── Notifications ───────────────────────────────────────────────────────


def send_notification(
    from_agent: str,
    to_agent: str,
    notification_type: str,
    subject: str,
    body: str | None = None,
    metadata: dict[str, Any] | None = None,
    task_id: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
    *,
    cur: Any = None,
) -> str | None:
    """Send an agent-to-agent notification. Returns notification UUID.

    With ``cur`` it is written in the caller's transaction, which commits it
    (or not) with the caller's own rows; a failure is then raised, not logged.
    """
    notif_id = str(uuid.uuid4())
    insert = """INSERT INTO crm_agent_notifications
                   (id, tenant_id, from_agent, to_agent, notification_type,
                    subject, body, metadata, task_id)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"""
    values = (
        notif_id,
        tenant_id,
        from_agent,
        to_agent,
        notification_type,
        subject,
        body,
        json.dumps(metadata) if metadata else None,
        task_id,
    )
    if cur is not None:
        cur.execute(insert, values)
        return notif_id
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(insert, values)
            conn.commit()
            _safe_audit(
                "create",
                "notification",
                notif_id,
                details={"from": from_agent, "to": to_agent, "type": notification_type},
            )
            return notif_id
        except Exception as e:
            conn.rollback()
            logger.error("Failed to send notification: %s", e)
            return None


def get_notification(
    notification_id: str, tenant_id: str = DEFAULT_TENANT
) -> dict[str, Any] | None:
    """Get a single agent notification by ID, or None when it does not exist.

    The inbox read is agent-scoped and limit-bounded, so it cannot answer
    "does this specific row exist" — which is exactly what a post-condition
    read-back needs after ``send_notification`` claims success.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT * FROM crm_agent_notifications WHERE id = %s AND tenant_id = %s",
            (notification_id, tenant_id),
        )
        row = cur.fetchone()
        return notification_to_dict(row) if row else None


def get_agent_inbox(
    agent_id: str,
    unread_only: bool = True,
    type_filter: str | None = None,
    limit: int = 50,
    tenant_id: str = DEFAULT_TENANT,
) -> list[dict[str, Any]]:
    """Get notifications for an agent, ordered by newest first.

    ``benchmark_digest`` rows are excluded unless asked for by name. They are
    alerts about agents being GRADED, addressed to the operator's agent like
    everything else here, and nothing acknowledges them — so an unfiltered read
    returned a pile that only grows (~230/day at the rate that made this
    necessary). Excluded, not hidden: pass ``type_filter="benchmark_digest"``
    and they come back, which is what makes them a queryable record of what the
    benchmark did rather than an inbox item nobody can clear.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        conditions = ["to_agent = %s", "tenant_id = %s"]
        params: list[Any] = [agent_id, tenant_id]
        if unread_only:
            conditions.append("read_at IS NULL")
        if type_filter:
            conditions.append("notification_type = %s")
            params.append(type_filter)
        else:
            conditions.append("notification_type <> %s")
            params.append(BENCHMARK_DIGEST_NOTIFICATION_TYPE)
        params.append(limit)
        cur.execute(
            f"""SELECT * FROM crm_agent_notifications
                WHERE {" AND ".join(conditions)}
                ORDER BY created_at DESC
                LIMIT %s""",
            params,
        )
        return [notification_to_dict(r) for r in cur.fetchall()]


def mark_notification_read(notification_id: str, tenant_id: str = DEFAULT_TENANT) -> bool:
    """Mark a notification as read."""
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE crm_agent_notifications SET read_at = NOW() WHERE id = %s AND tenant_id = %s AND read_at IS NULL",
                (notification_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            if ok:
                _safe_audit("update", "notification", notification_id, details={"action": "read"})
            return ok
        except Exception as e:
            conn.rollback()
            logger.error(
                "Failed to mark notification %s read: %s", sanitize_log(notification_id), e
            )
            return False


def acknowledge_notification(notification_id: str, tenant_id: str = DEFAULT_TENANT) -> bool:
    """Acknowledge a notification (marks as both read and acknowledged)."""
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """UPDATE crm_agent_notifications
                   SET read_at = COALESCE(read_at, NOW()), acknowledged_at = NOW()
                   WHERE id = %s AND tenant_id = %s AND acknowledged_at IS NULL""",
                (notification_id, tenant_id),
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            if ok:
                _safe_audit(
                    "update", "notification", notification_id, details={"action": "acknowledge"}
                )
            return ok
        except Exception as e:
            conn.rollback()
            logger.error("Failed to ack notification %s: %s", sanitize_log(notification_id), e)
            return False


def list_notifications(
    from_agent: str | None = None,
    to_agent: str | None = None,
    task_id: str | None = None,
    limit: int = 50,
    tenant_id: str = DEFAULT_TENANT,
) -> list[dict[str, Any]]:
    """List notifications with optional filters."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        conditions = ["tenant_id = %s"]
        params: list[Any] = [tenant_id]
        if from_agent:
            conditions.append("from_agent = %s")
            params.append(from_agent)
        if to_agent:
            conditions.append("to_agent = %s")
            params.append(to_agent)
        if task_id:
            conditions.append("task_id = %s")
            params.append(task_id)
        params.append(limit)
        cur.execute(
            f"""SELECT * FROM crm_agent_notifications
                WHERE {" AND ".join(conditions)}
                ORDER BY created_at DESC
                LIMIT %s""",
            params,
        )
        return [notification_to_dict(r) for r in cur.fetchall()]


# ─── Tenants ─────────────────────────────────────────────────────────────


def create_tenant(
    tenant_id: str,
    display_name: str,
    parent_tenant_id: str | None = None,
    settings: dict[str, Any] | None = None,
) -> str | None:
    """Create a tenant. Returns tenant ID.

    Raises ``InvalidSsoDomainError`` / ``SsoDomainConflictError`` when
    ``settings.sso_domains`` is malformed or names a domain another tenant
    already claims (see :mod:`robothor.crm.tenant_domains`).
    """
    settings = _validated_sso_settings(settings)
    with get_connection() as conn:
        cur = conn.cursor()
        if settings is not None and "sso_domains" in settings:
            _assert_sso_domains_unclaimed(cur, tenant_id, settings["sso_domains"])
        try:
            cur.execute(
                """INSERT INTO crm_tenants (id, display_name, parent_tenant_id, settings)
                   VALUES (%s, %s, %s, %s)""",
                (tenant_id, display_name, parent_tenant_id, json.dumps(settings or {})),
            )
            conn.commit()
            _safe_audit("create", "tenant", tenant_id, details={"display_name": display_name})
            return tenant_id
        except Exception as e:
            conn.rollback()
            logger.error("Failed to create tenant: %s", e)
            return None


def create_tenant_with_user(
    tenant_id: str,
    display_name: str,
    telegram_user_id: str,
    user_display_name: str,
    parent_tenant_id: str | None = None,
) -> str | None:
    """Create a tenant and its first user in a single transaction.

    Returns tenant ID on success, None on failure.

    Bound to the NEW tenant: the caller is usually a root shell, and with RLS
    enforcing the ``tenant_users`` row is refused under any other binding.
    (``crm_tenants`` has no RLS, so the tenant row itself is unaffected.)
    """
    from robothor.db.connection import tenant_scope

    with tenant_scope(tenant_id), get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """INSERT INTO crm_tenants (id, display_name, parent_tenant_id, settings)
                   VALUES (%s, %s, %s, '{}')""",
                (tenant_id, display_name, parent_tenant_id),
            )
            cur.execute(
                """INSERT INTO tenant_users
                   (telegram_user_id, display_name, tenant_id, role, is_active)
                   VALUES (%s, %s, %s, 'owner', TRUE)""",
                (telegram_user_id, user_display_name, tenant_id),
            )
            conn.commit()
            _safe_audit(
                "create",
                "tenant_with_user",
                tenant_id,
                details={"display_name": display_name, "telegram_user_id": telegram_user_id},
            )
            # Seed memory blocks for new tenant (via the crm.hooks seam so the
            # DAL stays import-clean of the memory subsystem).
            try:
                hooks.seed_blocks_for_tenant(tenant_id)
            except Exception:
                logger.warning("Failed to seed memory blocks for tenant %s", tenant_id)
            return tenant_id
        except Exception as e:
            conn.rollback()
            logger.error("Failed to create tenant with user: %s", e)
            return None


def get_tenant(tenant_id: str) -> dict[str, Any] | None:
    """Get a tenant by ID."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT * FROM crm_tenants WHERE id = %s", (tenant_id,))
        row = cur.fetchone()
        return tenant_to_dict(row) if row else None


def tenant_child_data_access(tenant_id: str) -> bool:
    """Whether ``tenant_id`` lets its unattended agents into its children's data.

    ``crm_tenants.child_data_access`` (migration 037). Half of the unattended
    grant ``run_identity.attach_tenant_access`` checks; the agent's manifest
    (``v2.child_tenant_access``) is the other half. A missing tenant is FALSE.
    """
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT child_data_access FROM crm_tenants WHERE id = %s", (tenant_id,))
        row = cur.fetchone()
    return bool(row and row[0] is True)


def list_tenants(parent_id: str | None = None, active_only: bool = True) -> list[dict[str, Any]]:
    """List tenants, optionally filtered by parent."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        conditions: list[str] = []
        params: list[Any] = []
        if active_only:
            conditions.append("active = TRUE")
        if parent_id:
            conditions.append("parent_tenant_id = %s")
            params.append(parent_id)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        cur.execute(
            f"SELECT * FROM crm_tenants {where} ORDER BY display_name",
            params,
        )
        return [tenant_to_dict(r) for r in cur.fetchall()]


#: How deep the tenant hierarchy may go below a root. ``resolve_accessible_
#: tenants`` walks descendants to this depth, so a tenant hung deeper would be
#: unreachable by the root operator who is supposed to administer it.
MAX_TENANT_DEPTH = 3


def tenant_parent_problem(tenant_id: str, parent_id: str) -> str | None:
    """Why ``parent_id`` may not become ``tenant_id``'s parent, or None.

    Refuses a missing parent, a tenant parented to itself or to one of its own
    descendants (a cycle), and a move that would put any tenant in the moved
    subtree deeper than :data:`MAX_TENANT_DEPTH`. ``tenant_id`` need not exist
    yet (a create), in which case its subtree is just itself.
    """
    if parent_id == tenant_id:
        return "a tenant cannot be its own parent"
    parent = get_tenant(parent_id)
    if not parent:
        return "parent tenant not found"

    # Depth of the new parent, and the cycle check, by walking its ancestors.
    depth = 0
    seen = {parent_id}
    current = parent.get("parentTenantId")
    while current:
        if current == tenant_id:
            return "that parent would create a cycle"
        if current in seen:
            return "the existing hierarchy already contains a cycle"
        seen.add(current)
        depth += 1
        if depth > MAX_TENANT_DEPTH:
            break
        row = get_tenant(current)
        current = row.get("parentTenantId") if row else None

    # Height of the subtree being moved (0 for a leaf or a new tenant).
    height = 0
    level = [tenant_id]
    while level and height <= MAX_TENANT_DEPTH:
        children = [c["id"] for t in level for c in list_tenants(parent_id=t, active_only=False)]
        if not children:
            break
        height += 1
        level = children

    if depth + 1 + height > MAX_TENANT_DEPTH:
        return f"the hierarchy may be at most {MAX_TENANT_DEPTH} levels below a root"
    return None


def _validated_sso_settings(settings: dict[str, Any] | None) -> dict[str, Any] | None:
    """``settings`` with its ``sso_domains`` normalized, or raise if malformed."""
    if settings is None or "sso_domains" not in settings:
        return settings
    return {**settings, "sso_domains": normalize_sso_domains(settings["sso_domains"])}


def _assert_sso_domains_unclaimed(cur: Any, tenant_id: str, domains: list[str]) -> None:
    """Raise ``SsoDomainConflictError`` if another tenant claims any of ``domains``.

    Takes a table lock first, in the caller's transaction, so two concurrent
    saves cannot both pass the check and leave one domain claimed twice. The
    lock is ``SHARE ROW EXCLUSIVE``: it conflicts with itself and with writes,
    never with reads, and is held only until this save commits.
    """
    if not domains:
        return
    cur.execute("LOCK TABLE crm_tenants IN SHARE ROW EXCLUSIVE MODE")
    cur.execute("SELECT id, settings FROM crm_tenants WHERE id <> %s", (tenant_id,))
    for other_id, other_settings in cur.fetchall():
        if isinstance(other_settings, str):
            other_settings = json.loads(other_settings)
        claimed = set(sso_domains_of({"settings": other_settings}))
        for domain in domains:
            if domain in claimed:
                raise SsoDomainConflictError(domain, other_id)


def update_tenant(tenant_id: str, **fields: Any) -> bool:
    """Update a tenant's fields.

    Raises ``InvalidSsoDomainError`` / ``SsoDomainConflictError`` when
    ``settings.sso_domains`` is malformed or names a domain another tenant
    already claims; every other failure is logged and returns ``False``.
    """
    if fields.get("settings") is not None:
        fields["settings"] = _validated_sso_settings(fields["settings"])
    col_map = {
        "display_name": "display_name",
        "parent_tenant_id": "parent_tenant_id",
        "active": "active",
    }
    sets: list[str] = []
    vals: list[Any] = []
    for key, col in col_map.items():
        if key in fields and fields[key] is not None:
            sets.append(f"{col} = %s")
            vals.append(fields[key])
    if "settings" in fields and fields["settings"] is not None:
        sets.append("settings = %s::jsonb")
        vals.append(json.dumps(fields["settings"]))
    if not sets:
        return False
    sets.append("updated_at = NOW()")
    vals.append(tenant_id)
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            settings = fields.get("settings")
            if settings is not None and "sso_domains" in settings:
                _assert_sso_domains_unclaimed(cur, tenant_id, settings["sso_domains"])
            cur.execute(
                f"UPDATE crm_tenants SET {', '.join(sets)} WHERE id = %s",
                vals,
            )
            ok: bool = cur.rowcount > 0
            conn.commit()
            return ok
        except SsoDomainConflictError:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            logger.error("Failed to update tenant %s: %s", sanitize_log(tenant_id), e)
            return False


# ─── Shared Working State ────────────────────────────────────────────────


def append_to_block(
    block_name: str,
    entry: str,
    max_entries: int = 20,
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Append a timestamped line to a memory block, trimming oldest entries."""
    timestamp = datetime.now(UTC).strftime("%H:%M")
    line = f"[{timestamp}] {entry}"
    if block_name == "working_context":
        # Count only appends against the line limit. A raw tail slice could
        # keep stale fact text while losing the generated section's header.
        try:
            return hooks.append_working_context(tenant_id, " ".join(line.splitlines()), max_entries)
        except Exception as exc:
            logger.error("Working context append failed: %s", type(exc).__name__)
            return False
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "SELECT content FROM agent_memory_blocks WHERE tenant_id = %s AND block_name = %s",
                (tenant_id, block_name),
            )
            row = cur.fetchone()
            if row and row[0]:
                lines = row[0].strip().split("\n")
            else:
                lines = []

            lines.append(line)
            # Trim to max_entries
            if len(lines) > max_entries:
                lines = lines[-max_entries:]

            new_content = "\n".join(lines)
            cur.execute(
                """INSERT INTO agent_memory_blocks
                   (tenant_id, block_name, content, last_written_at, write_count)
                   VALUES (%s, %s, %s, NOW(), 1)
                   ON CONFLICT (tenant_id, block_name) DO UPDATE
                   SET content = EXCLUDED.content, last_written_at = NOW(),
                       write_count = agent_memory_blocks.write_count + 1""",
                (tenant_id, block_name, new_content),
            )
            conn.commit()
            return True
        except Exception as e:
            conn.rollback()
            logger.error("Failed to append to block %s: %s", block_name.replace("\n", "\\n"), e)
            return False


# ─── Search & Metadata ───────────────────────────────────────────────────


def get_metadata_objects() -> list[dict[str, Any]]:
    """Return list of CRM table names and labels."""
    return [
        {"name": "crm_people", "label": "People"},
        {"name": "crm_companies", "label": "Companies"},
        {"name": "crm_notes", "label": "Notes"},
        {"name": "crm_tasks", "label": "Tasks"},
        {"name": "crm_conversations", "label": "Conversations"},
        {"name": "crm_messages", "label": "Messages"},
        {"name": "crm_tenants", "label": "Tenants"},
        {"name": "crm_agent_notifications", "label": "Notifications"},
    ]


def get_object_metadata(object_name: str) -> dict[str, Any] | None:
    """Return column info for a CRM table."""
    valid = {
        "crm_people",
        "crm_companies",
        "crm_notes",
        "crm_tasks",
        "crm_conversations",
        "crm_messages",
        "crm_tenants",
        "crm_agent_notifications",
    }
    if object_name not in valid:
        return None

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_name = %s
            ORDER BY ordinal_position
        """,
            (object_name,),
        )
        cols = cur.fetchall()
        return {"name": object_name, "columns": [dict(c) for c in cols]}


#: What ``search_records`` may be asked to search, by the names people use.
_SEARCHED = {
    "people": "crm_people",
    "companies": "crm_companies",
    "notes": "crm_notes",
    "tasks": "crm_tasks",
}
_SEARCHED_ALSO = {
    "person": "people",
    "contact": "people",
    "contacts": "people",
    "company": "companies",
    "note": "notes",
    "task": "tasks",
}


#: What is compared with the query, for each kind, in words.
_SEARCHED_IN = {
    "people": "name, email, phone, job title or company name",
    "companies": "name or website",
    "notes": "title or text",
    "tasks": "title or text",
}


def _searched_table(object_name: str) -> str:
    name = object_name.strip().lower().removeprefix("crm_")
    table = _SEARCHED.get(_SEARCHED_ALSO.get(name, name))
    if table is None:
        raise ValueError(f"objectName {object_name!r} is not one of {', '.join(_SEARCHED)}")
    return table


def search_records(
    query: str,
    object_name: str | None = None,
    limit: int = 20,
    tenant_id: str = DEFAULT_TENANT,
    *,
    scope: DataScope | None = None,
) -> list[dict[str, Any]]:
    """Cross-table keyword search on CRM entities.

    ``object_name``: one kind to search (``people``, ``companies``, ``notes``,
    ``tasks``, or the table's own name). Any other raises ``ValueError``: a kind
    that was ignored would answer with records nobody asked for.

    ``scope``: applied per sub-table since each has a different ownership
    shape —

      - ``crm_people`` has no ``person_id`` column (a person row IS the
        person, same as ``search_people``/``get_person``): restricted
        callers are limited to their own row (``id = scope.person_id``),
        with no org-general carve-out.
      - ``crm_notes`` / ``crm_tasks``: the usual "own data + shared" rule
        (``person_id = scope.person_id OR person_id IS NULL``), same as
        ``list_notes``/``list_tasks``.
      - ``crm_companies``: deliberately left UNSCOPED. Companies are
        org-general reference data with no ``person_id``/ownership concept
        at all, so every in-tenant caller may search them regardless of
        scope — there is nothing to restrict.
    """
    from robothor.crm.records import ACTIVE_LINK, PEOPLE_SEARCH, PEOPLE_TABLES

    found: list[list[dict[str, Any]]] = []
    pattern = f"%{query}%"

    tables: dict[str, tuple[str, ...]] = {
        "crm_people": (),  # as the Records screen searches them, below
        "crm_companies": ("name", "domain_name"),
        "crm_notes": ("title", "body"),
        "crm_tasks": ("title", "body"),
    }

    if object_name:
        table = _searched_table(object_name)
        tables = {table: tables[table]}

    restricted = scope is not None and scope.restricted

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        for table, cols in tables.items():
            conditions = " OR ".join(f"{c} ILIKE %s" for c in cols)
            params: list[Any] = [pattern] * len(cols)
            also = ""
            if table == "crm_people":
                conditions = (
                    f"id IN (SELECT p.id FROM {PEOPLE_TABLES} "
                    f"WHERE p.tenant_id = %s AND {PEOPLE_SEARCH.format(word='%s')})"
                )
                params = [tenant_id, *[pattern] * PEOPLE_SEARCH.count("{word}")]
                also = (
                    f", (SELECT coalesce(c.name, (SELECT min(ac.name) {ACTIVE_LINK})) "
                    f"FROM {PEOPLE_TABLES} WHERE p.id = crm_people.id) AS company_name"
                )
            scope_clause = ""
            if restricted:
                if table == "crm_people":
                    scope_clause = " AND id = %s"
                    params.append(scope.person_id)  # type: ignore[union-attr]
                elif table in ("crm_notes", "crm_tasks"):
                    scope_clause = " AND (person_id = %s OR person_id IS NULL)"
                    params.append(scope.person_id)  # type: ignore[union-attr]
                # crm_companies: unscoped by design — see docstring.
            cur.execute(
                f"SELECT *, '{table}' as _table{also} FROM {table} "
                f"WHERE deleted_at IS NULL AND tenant_id = %s AND ({conditions}){scope_clause} "
                f"ORDER BY updated_at DESC LIMIT %s",
                [tenant_id, *params, limit],
            )
            found.append([dict(r) for r in cur.fetchall()])

    # In turn, so the people at a company do not crowd the company itself out.
    return [row for rows in zip_longest(*found) for row in rows if row is not None][:limit]


def search_answer(
    results: list[dict[str, Any]], query: str, object_name: str | None, limit: int
) -> dict[str, Any]:
    """What a tool says of a search. An empty or cut-off list says so: read as
    "there are none", it is told to a person as a fact."""
    out: dict[str, Any] = {"results": results, "count": len(results)}
    if not results:
        kinds = [
            k for k, t in _SEARCHED.items() if not object_name or _searched_table(object_name) == t
        ]
        where = "; ".join(f"{kind} by {_SEARCHED_IN[kind]}" for kind in kinds)
        out["note"] = (
            f"Nothing holds the words {query!r}. This looked for {where}, among the records this "
            "person may see, and nowhere else. Say the search found nothing, not that none exist."
        )
    elif len(results) >= limit:
        out["note"] = f"The first {limit} only; there may be more."
    return out


def check_health() -> dict[str, Any]:
    """Quick health check: count people + conversations."""
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM crm_people WHERE deleted_at IS NULL")
        people_count: int = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM crm_conversations")
        conv_count: int = cur.fetchone()[0]
        return {"status": "ok", "people": people_count, "conversations": conv_count}


# ─── Owner Identity ──────────────────────────────────────────────────────


def get_owner_person(tenant_id: str = DEFAULT_TENANT, *, cur: Any = None) -> dict[str, Any]:
    """Return the ``crm_people`` row for this tenant's operator.

    Resolution order:
      1. ``tenant_users.role='owner'`` with a non-null ``person_id`` — joined
         to ``crm_people``.
      2. ``owner.yaml`` email → ``crm_people`` lookup (one-shot fallback for
         instances that haven't completed ``bootstrap_owner_person_links``).

    Returns an empty dict (not None) when no operator is configured, so
    ``get_owner_person(...)["id"]`` returns ``None`` rather than raising.
    Callers that need presence should check ``if row.get("id")``.

    ``cur``: a ``RealDictCursor`` the caller already holds, to run the lookup
    on instead of checking out a second connection.
    """
    if cur is not None:
        return _owner_person_on(cur, tenant_id)
    with get_connection() as conn:
        return _owner_person_on(conn.cursor(cursor_factory=RealDictCursor), tenant_id)


def _owner_person_on(cur: Any, tenant_id: str) -> dict[str, Any]:
    """The operator lookup of :func:`get_owner_person`, on ``cur``."""
    cur.execute(
        """
        SELECT p.*
        FROM tenant_users u
        JOIN crm_people p ON p.id = u.person_id
        WHERE u.tenant_id = %s
          AND u.role = 'owner'
          AND u.person_id IS NOT NULL
          AND p.deleted_at IS NULL
          AND p.tenant_id = %s
        LIMIT 1
        """,
        (tenant_id, tenant_id),
    )
    row = cur.fetchone()
    if row:
        return person_to_dict(row)

    # Fallback — owner.yaml configured but bootstrap hasn't run yet.
    from robothor.owner_config import load_owner_config

    config = load_owner_config()
    if config is None or config.tenant_id != tenant_id:
        return {"id": None}

    cur.execute(
        """
        SELECT p.*
        FROM crm_people p
        WHERE p.deleted_at IS NULL
          AND p.tenant_id = %s
          AND LOWER(p.email) = %s
        ORDER BY p.updated_at DESC
        LIMIT 1
        """,
        (tenant_id, config.email),
    )
    row = cur.fetchone()
    return person_to_dict(row) if row else {"id": None}


def bootstrap_owner_person_links() -> dict[str, Any]:
    """Ensure ``tenant_users.role='owner'`` is linked to a CRM person.

    Idempotent — safe to call on every daemon start:
      - No ``owner.yaml`` / env vars → no-op.
      - Operator row missing → create it from the config.
      - Owner row already linked → no-op.
      - Owner row unlinked → link it (respects the partial unique index).

    Returns a dict describing what happened, for logging and tests.
    """
    from robothor.owner_config import load_owner_config

    result: dict[str, Any] = {"linked": False, "created_person": False}
    config = load_owner_config()
    if config is None:
        result["reason"] = "no owner config"
        return result

    result["tenant_id"] = config.tenant_id
    result["email"] = config.email

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT id, person_id
            FROM tenant_users
            WHERE tenant_id = %s AND role = 'owner'
            ORDER BY id
            LIMIT 1
            """,
            (config.tenant_id,),
        )
        owner_row = cur.fetchone()
        if not owner_row:
            result["reason"] = "no tenant_users row with role='owner'"
            logger.info("bootstrap_owner_person_links: %s", result["reason"])
            return result

        if owner_row["person_id"]:
            result["reason"] = "already linked"
            result["person_id"] = owner_row["person_id"]
            return result

        # Find the operator's crm_people row by email.
        cur.execute(
            """
            SELECT id FROM crm_people
            WHERE deleted_at IS NULL
              AND tenant_id = %s
              AND LOWER(email) = %s
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (config.tenant_id, config.email),
        )
        person_row = cur.fetchone()

        if person_row:
            person_id = person_row["id"]
        else:
            person_id = create_person(
                config.first_name,
                config.last_name,
                email=config.email,
                phone=config.phone,
                tenant_id=config.tenant_id,
            )
            if not person_id:
                result["reason"] = "create_person was blocked"
                logger.warning("bootstrap_owner_person_links: %s", result["reason"])
                return result
            result["created_person"] = True

        # Scope the UPDATE by id so we only link the single owner row we
        # selected above. A tenant may carry multiple unlinked owner rows
        # (the state scripts/merge_operator_duplicates.py exists to repair);
        # an unscoped UPDATE would assign them the same person_id and trip
        # the uq_tenant_users_owner_person partial unique index from 039.
        cur.execute(
            "UPDATE tenant_users SET person_id = %s WHERE id = %s",
            (person_id, owner_row["id"]),
        )
        conn.commit()

        result["linked"] = True
        result["person_id"] = person_id
        logger.info(
            "bootstrap_owner_person_links: linked tenant=%s → person_id=%s%s",
            config.tenant_id,
            person_id,
            " (created)" if result["created_person"] else "",
        )
        return result


# ─── Contact Resolution ──────────────────────────────────────────────────


def resolve_contact(
    channel: str,
    identifier: str,
    name: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any]:
    """Resolve a channel identifier to a person_id. Creates person if needed.

    Upserts into ``contact_identifiers`` and returns the resolved row.

    Owner priority: when the channel identifier has no existing mapping and
    the caller-provided ``name`` matches the operator's first/last/nickname
    (via :class:`robothor.owner_config.OwnerConfig.matches_name`), the owner's
    CRM row is preferred over other contacts sharing the name. A channel
    identifier already mapped to a non-owner person is **not** overridden —
    an explicit mapping always wins over a name-only heuristic.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)

        # Check existing mapping (scoped to tenant — unique key is (tenant_id, channel, identifier))
        cur.execute(
            "SELECT * FROM contact_identifiers WHERE tenant_id = %s AND channel = %s AND identifier = %s",
            (tenant_id, channel, identifier),
        )
        existing = cur.fetchone()

        person_id = None
        display = name or (existing["display_name"] if existing else identifier)

        if existing:
            person_id = existing.get("person_id")

        # An email address is exact: a person whose record already carries it
        # IS that person. `search_people` below matches first and last name
        # only, so a contact created directly (never through a channel) used to
        # resolve to nobody: the lookup by its own address failed, and an
        # identifier row with no person was left behind. It runs BEFORE the
        # owner-priority heuristic below: that one goes on a display name
        # alone, and a sender who merely shares the operator's first name
        # must not be mapped to the operator when their own record carries
        # the address they wrote from.
        if not person_id and channel == "email" and identifier.strip():
            cur.execute(
                """
                SELECT id FROM crm_people
                WHERE tenant_id = %s AND deleted_at IS NULL AND lower(email) = lower(%s)
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (tenant_id, identifier.strip()),
            )
            by_email = cur.fetchone()
            if by_email:
                person_id = by_email["id"]

        # Owner priority: only when no existing identifier mapping disambiguates,
        # and only on a name-driven lookup.
        if not person_id and name:
            from robothor.owner_config import load_owner_config

            owner_cfg = load_owner_config()
            if (
                owner_cfg is not None
                and owner_cfg.tenant_id == tenant_id
                and owner_cfg.matches_name(name)
            ):
                owner_row = get_owner_person(tenant_id)
                if owner_row.get("id"):
                    person_id = owner_row["id"]

        # If no person_id, search or create
        if not person_id:
            search_term = name or identifier
            people = search_people(search_term, tenant_id=tenant_id)
            if people:
                person_id = people[0]["id"]
            elif name:
                parts = name.split(None, 1)
                first = parts[0]
                last = parts[1] if len(parts) > 1 else ""
                email = identifier if channel == "email" else None
                phone = identifier if channel in ("voice", "sms") else None
                person_id = create_person(
                    first, last, email=email, phone=phone, tenant_id=tenant_id
                )

        # Upsert the mapping — must match the (tenant_id, channel, identifier) unique key
        cur.execute(
            """
            INSERT INTO contact_identifiers (tenant_id, channel, identifier, display_name, person_id)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, channel, identifier) DO UPDATE SET
                display_name = COALESCE(EXCLUDED.display_name, contact_identifiers.display_name),
                person_id = COALESCE(EXCLUDED.person_id, contact_identifiers.person_id),
                updated_at = NOW()
            RETURNING *
            """,
            (tenant_id, channel, identifier, display, person_id),
        )
        result = cur.fetchone()
        conn.commit()

        _safe_audit(
            "resolve",
            "contact",
            str(person_id) if person_id else None,
            details={
                "channel": channel,
                "identifier": identifier,
                "name": name,
                "person_id": str(person_id) if person_id else None,
                "existed": existing is not None,
            },
        )

        return dict(result) if result else {}


def get_conversations_for_contact(
    person_id: str, tenant_id: str = DEFAULT_TENANT
) -> list[dict[str, Any]]:
    """Get all conversations for a person, newest first."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT * FROM crm_conversations
            WHERE person_id = %s AND tenant_id = %s
            ORDER BY last_activity_at DESC NULLS LAST
            """,
            (person_id, tenant_id),
        )
        return [conversation_to_dict(r) for r in cur.fetchall()]


def create_conversation(
    person_id: str,
    inbox_name: str = "Robothor Bridge",
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any] | None:
    """Create a new conversation for a person."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            cur.execute(
                """
                INSERT INTO crm_conversations (person_id, status, inbox_name, last_activity_at, tenant_id)
                VALUES (%s, 'open', %s, NOW(), %s)
                RETURNING *
                """,
                (person_id, inbox_name, tenant_id),
            )
            row = cur.fetchone()
            conn.commit()
            if row:
                _safe_audit(
                    "create",
                    "conversation",
                    str(row["id"]),
                    details={"person_id": person_id, "inbox_name": inbox_name},
                )
            return conversation_to_dict(row) if row else None
        except Exception as e:
            conn.rollback()
            logger.error("Failed to create conversation: %s", e)
            return None


def get_conversation_by_reference(
    system: str, external_id: str, *, tenant_id: str = DEFAULT_TENANT
) -> dict[str, Any] | None:
    """The conversation ``open_conversation_by_reference`` made for this reference, or ``None``."""
    ref = {"system": (system or "").strip(), "id": (external_id or "").strip()}
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT id FROM crm_conversations "
            "WHERE tenant_id = %s AND additional_attributes->'externalRef' = %s::jsonb "
            "ORDER BY id LIMIT 1",
            (tenant_id, json.dumps(ref)),
        )
        row = cur.fetchone()
    return get_conversation(int(row["id"]), tenant_id) if row else None


def get_message_by_external_id(
    conversation_id: int, external_id: str, *, tenant_id: str = DEFAULT_TENANT
) -> dict[str, Any] | None:
    """The message ``send_message`` recorded under this outside id, or ``None``."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT m.* FROM crm_conversations c "
            "JOIN crm_messages m ON m.tenant_id = c.tenant_id "
            "AND m.id = (c.additional_attributes->'messageRefs'->>%s)::int "
            "WHERE c.id = %s AND c.tenant_id = %s",
            ((external_id or "").strip(), conversation_id, tenant_id),
        )
        row = cur.fetchone()
    return dict(row) if row else None


class _ConversationRefusedError(Exception):
    """A refusal raised after the transaction was already ended cleanly."""


def open_conversation_by_reference(
    system: str,
    external_id: str,
    *,
    subject: str,
    person_id: str | None = None,
    company_id: str | None = None,
    channel: str = "agent",
    scope: DataScope | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any]:
    """Open the conversation an outside system knows as ``external_id``, once.

    The reference ``(system, external_id)`` is idempotent per tenant: a second
    call with it returns the conversation the first made, unchanged, with
    ``created: False``. A conversation belongs to a person, a company or both,
    each a live row of this tenant. ``channel`` is stored as the inbox name.

    The reference, the subject and the company live in
    ``crm_conversations.additional_attributes``; a transaction-scoped advisory
    lock on the reference serializes concurrent opens, so two racing calls
    make one row. Returns ``{"id", "created", "conversation"}``; refusals
    raise ``ValueError``. With a restricted ``scope``, a reference that
    already belongs to a conversation the session may not see is refused,
    without saying whose it is.
    """
    system = _required_text(system, "system")
    external_id = _required_text(external_id, "external_id")
    subject = _required_text(subject, "subject")
    channel = (channel or "").strip() or "agent"
    person_id = (person_id or "").strip() or None
    company_id = (company_id or "").strip() or None
    if person_id is None and company_id is None:
        raise ValueError("a conversation needs a person or a company")
    ref = {"system": system, "id": external_id}

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        try:
            if person_id is not None:
                _require_row(cur, "crm_people", person_id, tenant_id, "person", share=True)
            if company_id is not None:
                _require_row(cur, "crm_companies", company_id, tenant_id, "company", share=True)
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (json.dumps(["crm_conversation_ref", tenant_id, system, external_id]),),
            )
            cur.execute(
                "SELECT id, person_id, additional_attributes FROM crm_conversations "
                "WHERE tenant_id = %s AND additional_attributes->'externalRef' = %s::jsonb "
                "ORDER BY id LIMIT 1",
                (tenant_id, json.dumps(ref)),
            )
            found = cur.fetchone()
            if found and not _conversation_visible(found, scope):
                # Nothing written yet: end the transaction (and the lock) cleanly.
                conn.commit()
                raise _ConversationRefusedError(
                    "that outside reference belongs to a conversation this session cannot open"
                )
            if found:
                conn.commit()
                convo_id = int(found["id"])
                created = False
            else:
                attributes: dict[str, Any] = {"externalRef": ref, "subject": subject}
                if company_id is not None:
                    attributes["companyId"] = company_id
                cur.execute(
                    """
                    INSERT INTO crm_conversations
                        (person_id, status, inbox_name, last_activity_at, tenant_id,
                         additional_attributes)
                    VALUES (%s, 'open', %s, NOW(), %s, %s::jsonb)
                    RETURNING id
                    """,
                    (person_id, channel, tenant_id, json.dumps(attributes)),
                )
                convo_id = int(cur.fetchone()["id"])
                conn.commit()
                created = True
                _safe_audit(
                    "create",
                    "conversation",
                    str(convo_id),
                    tenant_id=tenant_id,
                    details={
                        "person_id": person_id,
                        "company_id": company_id,
                        "inbox_name": channel,
                        "system": system,
                    },
                )
        except _ConversationRefusedError as refused:
            raise ValueError(str(refused)) from None
        except Exception:
            conn.rollback()
            raise
    return {
        "id": convo_id,
        "created": created,
        "conversation": get_conversation(convo_id, tenant_id, scope=scope),
    }


def get_timeline(identifier: str, tenant_id: str = DEFAULT_TENANT) -> dict[str, Any]:
    """Get unified timeline for a contact across CRM data.

    Looks up a contact by identifier (email, phone, name), then gathers
    their person record and conversation history.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)

        # Find all identifiers for this person
        cur.execute(
            "SELECT * FROM contact_identifiers WHERE identifier = %s OR display_name ILIKE %s",
            (identifier, f"%{identifier}%"),
        )
        mappings = cur.fetchall()

        timeline: dict[str, Any] = {
            "identifier": identifier,
            "mappings": [dict(m) for m in mappings],
            "conversations": [],
        }

        if not mappings:
            return timeline

        # Get person data
        for m in mappings:
            pid = m.get("person_id")
            if pid:
                person = get_person(str(pid), tenant_id=tenant_id)
                if person:
                    timeline["person"] = person
                    break

        # Get conversations
        for m in mappings:
            pid = m.get("person_id")
            if pid:
                convos = get_conversations_for_contact(str(pid), tenant_id=tenant_id)
                timeline["conversations"] = convos
                break

        return timeline


# ─── Agent Reviews ───────────────────────────────────────────────────────


def create_review(
    agent_id: str,
    reviewer: str,
    reviewer_type: str,
    rating: int | None,
    categories: dict[str, Any] | None = None,
    feedback: str | None = None,
    action_items: list[str] | None = None,
    run_id: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> str | None:
    """Create an agent review. Returns review UUID.

    ``categories`` is JSON-serialized as-is — any JSON-compatible nested shape
    is accepted, not only ``dict[str, int]``.

    ``rating`` is NULL-able. A reviewer that could not measure the agent has
    no grade to give, and the clamp below used to force every caller to invent
    one — which is exactly how the nightly goal review turned "we measured
    nothing" into a neutral 3/5. NULL is stored as NULL (migration 102 drops
    the NOT NULL); every aggregate over this column already ignores NULLs.
    """
    review_id = str(uuid.uuid4())
    if rating is not None:
        rating = max(1, min(5, rating))  # clamp to 1-5
    with get_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """INSERT INTO agent_reviews
                   (id, tenant_id, agent_id, run_id, reviewer, reviewer_type,
                    rating, categories, feedback, action_items)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    review_id,
                    tenant_id,
                    agent_id,
                    run_id,
                    reviewer,
                    reviewer_type,
                    rating,
                    json.dumps(categories) if categories else None,
                    feedback,
                    action_items,
                ),
            )
            conn.commit()
            return review_id
        except Exception as e:
            conn.rollback()
            logger.error("Failed to create review for %s: %s", agent_id, e)
            return None


def get_reviews(
    agent_id: str,
    days: int = 30,
    reviewer_type: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> list[dict[str, Any]]:
    """Get recent reviews for an agent."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        sql = """
            SELECT id, agent_id, run_id, reviewer, reviewer_type,
                   rating, categories, feedback, action_items, created_at
            FROM agent_reviews
            WHERE agent_id = %s AND tenant_id = %s
              AND created_at > NOW() - make_interval(days := %s)
        """
        params: list[Any] = [agent_id, tenant_id, days]
        if reviewer_type:
            sql += " AND reviewer_type = %s"
            params.append(reviewer_type)
        sql += " ORDER BY created_at DESC"
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]


def get_review_summary(
    agent_id: str,
    days: int = 30,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any]:
    """Get aggregate review stats for an agent."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT COUNT(*) as count,
                   COUNT(rating) as rated_count,
                   ROUND(AVG(rating)::numeric, 2) as avg_rating
            FROM agent_reviews
            WHERE agent_id = %s AND tenant_id = %s
              AND created_at > NOW() - make_interval(days := %s)
            """,
            (agent_id, tenant_id, days),
        )
        row = cur.fetchone()
        count = row["count"] if row else 0
        # AVG skips NULL ratings, COUNT(*) does not. Report both so an average
        # over 2 of 20 reviews cannot be read as an average over 20.
        rated_count = row["rated_count"] if row else 0
        avg_rating = float(row["avg_rating"]) if row and row["avg_rating"] else None

        # Get recent feedback
        cur.execute(
            """
            SELECT feedback, rating, reviewer
            FROM agent_reviews
            WHERE agent_id = %s AND tenant_id = %s
              AND created_at > NOW() - make_interval(days := %s)
              AND feedback IS NOT NULL AND feedback != ''
            ORDER BY created_at DESC
            LIMIT 5
            """,
            (agent_id, tenant_id, days),
        )
        recent_feedback = [dict(r) for r in cur.fetchall()]

        return {
            "count": count,
            "rated_count": rated_count,
            "avg_rating": avg_rating,
            "recent_feedback": recent_feedback,
        }


# ═════════════════════════════════════════════════════════════════════════════
# Contact 360 — unified per-person view across every channel.
#
# timeline_activity is the denormalized index; per-channel fetchers return
# full bodies joined back via participant junctions.
# ═════════════════════════════════════════════════════════════════════════════


# What of a person's record is contact with them, for a reader who may see the CRM
# but not the assistant's own records. Named one by one, so a new channel or a new
# kind of activity starts out hidden: the channel bus files every assistant chat it
# has no name for as ``conversation_message``, the type old CRM conversations use too.
_CONTACT_CHANNELS = ("email", "sms")
CONTACT_ACTIVITY = """(activity_type IN ('email', 'sms', 'voice_call', 'calendar_event',
                          'note', 'task', 'task_status_change')
       OR (activity_type = 'conversation_message' AND source_table = 'crm_messages'))"""


def get_person_timeline(
    person_id: str,
    *,
    limit: int = 50,
    before: Any = None,
    channels: list[str] | None = None,
    contact_only: bool = False,
    tenant_id: str = DEFAULT_TENANT,
) -> list[dict[str, Any]]:
    """Merged chronological feed for a contact (one indexed scan).

    ``contact_only`` leaves out agent runs, remembered facts and assistant chats.
    """
    where = ["tenant_id = %s", "person_id = %s"]
    params: list[Any] = [tenant_id, person_id]
    if before is not None:
        where.append("occurred_at < %s")
        params.append(before)
    if channels:
        where.append("channel = ANY(%s)")
        params.append(list(channels))
    if contact_only:
        where.append(CONTACT_ACTIVITY)
    params.append(limit)
    sql = f"""
        SELECT id, occurred_at, activity_type, source_table, source_id,
               channel, direction, title, snippet, agent_id, metadata
          FROM timeline_activity
         WHERE {" AND ".join(where)}
         ORDER BY occurred_at DESC, id DESC
         LIMIT %s
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]


def get_person_summary(
    person_id: str,
    tenant_id: str = DEFAULT_TENANT,
    *,
    contact_only: bool = False,
) -> dict[str, Any]:
    """Count per activity_type + last touch; ``contact_only`` as in the timeline."""
    params = (tenant_id, person_id)
    kept = f"AND {CONTACT_ACTIVITY}" if contact_only else ""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            f"""
            SELECT activity_type, COUNT(*) AS n
              FROM timeline_activity
             WHERE tenant_id = %s AND person_id = %s {kept}
             GROUP BY activity_type
            """,  # noqa: S608 - constants only
            params,
        )
        counts = {r["activity_type"]: r["n"] for r in cur.fetchall()}

        cur.execute(
            f"""
            SELECT MAX(occurred_at) AS last_touched_at
              FROM timeline_activity
             WHERE tenant_id = %s AND person_id = %s {kept}
            """,  # noqa: S608 - constants only
            params,
        )
        row = cur.fetchone()
        last_touched_at = row["last_touched_at"] if row else None

    return {"counts": counts, "last_touched_at": last_touched_at}


def get_person_messages(
    person_id: str,
    *,
    channel: str | None = None,
    contact_only: bool = False,
    limit: int = 100,
    tenant_id: str = DEFAULT_TENANT,
    scope: DataScope | None = None,
) -> list[dict[str, Any]] | dict[str, Any]:
    """The newest full message bodies, newest first, joined via message_participant.

    ``contact_only`` keeps email and text messages, and no assistant chat.

    ``scope``: a caller-supplied ``person_id`` with no ownership check is an
    IDOR — a restricted caller could read anyone's message bodies by
    supplying their ``person_id``. A person's messages are inherently
    person-linked — unlike ``list_messages``'s conversation, there is no
    ``person_id IS NULL`` org-general case here. Fail closed, same own-row-
    only rule as ``get_contact_360``: a restricted caller requesting anyone
    but their own ``person_id`` is refused outright, no query issued.
    """
    if scope is not None and scope.restricted and person_id != scope.person_id:
        return {"error": "Access denied — restricted to your own record"}
    where = ["m.tenant_id = %s", "mp.person_id = %s"]
    params: list[Any] = [tenant_id, person_id]
    if channel:
        where.append("m.channel = %s")
        params.append(channel)
    if contact_only:
        where.append("m.channel = ANY(%s)")
        params.append(list(_CONTACT_CHANNELS))
    params.append(limit)
    sql = f"""
        SELECT * FROM (
            SELECT DISTINCT ON (m.id)
                   m.id, m.thread_id, m.channel, m.direction,
                   m.external_message_id, m.subject, m.body_text, m.snippet,
                   m.occurred_at, m.created_at, mp.role
              FROM message m
              JOIN message_participant mp ON mp.message_id = m.id
             WHERE {" AND ".join(where)}
             ORDER BY m.id
        ) found
         ORDER BY occurred_at DESC, id
         LIMIT %s
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]


def get_person_calls(
    person_id: str,
    *,
    limit: int = 100,
    tenant_id: str = DEFAULT_TENANT,
) -> list[dict[str, Any]]:
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT id, direction, from_number, to_number, status,
                   duration_ms, twilio_call_sid, recording_url,
                   ai_summary, started_at, ended_at
              FROM call_log
             WHERE tenant_id = %s AND person_id = %s
             ORDER BY started_at DESC
             LIMIT %s
            """,
            (tenant_id, person_id, limit),
        )
        return [dict(r) for r in cur.fetchall()]


def get_person_events(
    person_id: str,
    *,
    limit: int = 100,
    tenant_id: str = DEFAULT_TENANT,
) -> list[dict[str, Any]]:
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT DISTINCT ON (ce.id)
                   ce.id, ce.provider, ce.external_event_id, ce.google_event_id,
                   ce.title, ce.description,
                   ce.location, ce.start_at, ce.end_at, ce.hangout_link,
                   ce.status, cep.role, cep.response_status
              FROM calendar_event ce
              JOIN calendar_event_participant cep ON cep.event_id = ce.id
             WHERE ce.tenant_id = %s
               AND cep.person_id = %s
             ORDER BY ce.id, ce.start_at DESC
             LIMIT %s
            """,
            (tenant_id, person_id, limit),
        )
        return [dict(r) for r in cur.fetchall()]


def get_person_tasks(
    person_id: str,
    *,
    limit: int = 100,
    tenant_id: str = DEFAULT_TENANT,
) -> list[dict[str, Any]]:
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT id, title, body, status, due_at, created_at, updated_at
              FROM crm_tasks
             WHERE tenant_id = %s AND person_id = %s
               AND deleted_at IS NULL
             ORDER BY updated_at DESC
             LIMIT %s
            """,
            (tenant_id, person_id, limit),
        )
        return [dict(r) for r in cur.fetchall()]


def get_person_notes(
    person_id: str,
    *,
    limit: int = 100,
    tenant_id: str = DEFAULT_TENANT,
) -> list[dict[str, Any]]:
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT id, title, body, created_at, updated_at
              FROM crm_notes
             WHERE tenant_id = %s AND person_id = %s
               AND deleted_at IS NULL
             ORDER BY updated_at DESC
             LIMIT %s
            """,
            (tenant_id, person_id, limit),
        )
        return [dict(r) for r in cur.fetchall()]


def get_person_runs(
    person_id: str,
    *,
    limit: int = 100,
    tenant_id: str = DEFAULT_TENANT,
) -> list[dict[str, Any]]:
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT id, agent_id, trigger_type, status, started_at,
                   completed_at, duration_ms, output_text
              FROM agent_runs
             WHERE tenant_id = %s AND person_id = %s
             ORDER BY created_at DESC
             LIMIT %s
            """,
            (tenant_id, person_id, limit),
        )
        return [dict(r) for r in cur.fetchall()]


def get_model_reach_24h(*, tenant_id: str = DEFAULT_TENANT) -> list[dict[str, Any]]:
    """Runs per model over the last 24 hours, busiest first.

    One aggregate, for the warmup host-state section
    (``robothor/engine/host_state.py``). It answers exactly one question --
    "is the fleet actually reaching its primary model?" -- which an agent
    otherwise answers from recalled memory and gets backwards: on 2026-09-13
    main reported the fleet "mostly running on fallback models" on a day when
    98.8% of runs landed on the primary.

    A run whose ``model_used`` is NULL never reached a model at all. The NULL
    is preserved rather than coalesced to the string ``'none'``: as a string it
    is an ordinary row, and the caller rendered it as a model name ("the next
    model is none with 8"), and it could even win the busiest slot. The caller
    separates it out and says "N runs reached no model" instead — counted, but
    never named as a model and never in a share's denominator.

    Bounded by ``statement_timeout``: this runs inside a warmup preamble, where
    the ``systemctl`` probe beside it has a sub-second ceiling and an unbounded
    query would be the asymmetry that makes the whole section unbounded.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        # LOCAL: scoped to this transaction, so a pooled connection is not
        # left carrying the limit for whatever runs on it next.
        cur.execute("SET LOCAL statement_timeout = 1000")
        cur.execute(
            """
            SELECT model_used,
                   COUNT(*)::int AS runs
              FROM agent_runs
             WHERE tenant_id = %s
               AND created_at > now() - interval '24 hours'
             GROUP BY 1
             ORDER BY 2 DESC
            """,
            (tenant_id,),
        )
        return [dict(r) for r in cur.fetchall()]


def get_person_memory(
    person_id: str,
    *,
    limit: int = 50,
    tenant_id: str = DEFAULT_TENANT,
) -> list[dict[str, Any]]:
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT id, fact_text, category, entities, importance_score,
                   decay_score, created_at, last_accessed
              FROM memory_facts
             WHERE tenant_id = %s AND person_id = %s
               AND scope_kind = 'shared'  -- derived for every reader: shared facts only (memory/visibility.py)
               AND is_active = TRUE
             ORDER BY importance_score DESC, created_at DESC
             LIMIT %s
            """,
            (tenant_id, person_id, limit),
        )
        return [dict(r) for r in cur.fetchall()]


def get_contact_360(
    person_id: str,
    *,
    tenant_id: str = DEFAULT_TENANT,
    timeline_limit: int = 50,
    scope: DataScope | None = None,
) -> dict[str, Any]:
    """One-call holistic view: person + summary + recent timeline + open
    tasks + recent notes + memory snippets + affiliations (each with its
    company's parent chain, nearest first). Agent-facing convenience.

    ``scope``: this is a "give me everything about person X" call, not a
    row-filtered listing — there's no org-general carve-out to fall back to.
    A restricted caller requesting anyone but their own ``person_id`` is
    denied outright (own-row-only, same rule as ``get_person``/``search_people``).
    """
    if scope is not None and scope.restricted and person_id != scope.person_id:
        return {"error": "Access denied — restricted to your own record"}
    person = get_person(person_id, tenant_id=tenant_id)
    if not person:
        return {"error": f"person not found: {person_id}"}
    return {
        "person": person,
        "summary": get_person_summary(person_id, tenant_id=tenant_id),
        "timeline": get_person_timeline(person_id, limit=timeline_limit, tenant_id=tenant_id),
        "open_tasks": [
            t for t in get_person_tasks(person_id, tenant_id=tenant_id) if t.get("status") != "DONE"
        ],
        "recent_notes": get_person_notes(person_id, limit=10, tenant_id=tenant_id),
        "memory": get_person_memory(person_id, limit=10, tenant_id=tenant_id),
        "affiliations": [
            {
                **aff,
                "parentChain": get_company_parent_chain(aff["companyId"], tenant_id=tenant_id),
            }
            for aff in list_affiliations(
                person_id=person_id, active_only=False, tenant_id=tenant_id
            )
        ],
    }
