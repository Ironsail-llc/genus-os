"""One list of people or companies over several organizations (tenants).

A parent tenant holds few records of its own; its child tenants hold the rest.
These are the lists of ``robothor.crm.records`` read over a set of tenants the
caller has already decided may be read, with each row naming the one it is from.

* Authorisation is the CALLER's job, as in ``robothor.tenancy.rollup``.
* Each tenant is read inside its own ``tenant_scope``, by the same query as when
  it is read alone. No query spans two tenants, so row-level security holds at
  the database throughout, and nothing is copied or merged.
* For one order over all of them, each tenant gives the sort value and id of its
  first ``offset + limit`` rows, and the database sorts those: names compare by
  its collation, which no sort in Python reproduces. That statement reads no
  table. Only the rows of the page asked for are then read in full.
* A tenant that cannot be read is named in ``unreadable``, its rows are missing
  from the list and the total, and the rest are answered. When none can be read
  the error is raised: an empty list would be a lie.

Synchronous and blocking: call it off the event loop.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Literal

from psycopg2.extras import RealDictCursor

from robothor.crm.records import (
    Listing,
    _bounds,
    companies_listing,
    list_affiliation_roles,
    list_companies_page,
    list_people_page,
    people_listing,
)
from robothor.db.connection import get_connection, tenant_scope
from robothor.tenancy.rollup import _tenant_meta

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

logger = logging.getLogger(__name__)

#: How far into a list over several tenants a page may reach. Every page reads
#: this many keys per tenant at most; one tenant alone has no such limit.
MAX_DEPTH = 10_000

#: The array type of each sort value that is not a time.
_SORT_TYPES = {"name": "text", "company": "text", "people": "bigint"}


class TooFarError(ValueError):
    """A page beyond :data:`MAX_DEPTH`."""


def organization(
    organization_id: str,
    name: str | None = None,
    kind: Literal["local", "federated"] = "local",
) -> dict[str, str]:
    """Which organization a record belongs to, as every API answer says it.

    ``local`` is a tenant of this installation and ``id`` its tenant id.
    ``federated`` is for a record from a connected installation, ``id`` being the
    connection's peer id. No record arrives that way today: federation carries
    agent runs, health and pairing, never people or companies.
    """
    return {"id": organization_id, "name": name or organization_id, "kind": kind}


def organizations(tenant_ids: Sequence[str]) -> list[dict[str, str]]:
    """The label of each tenant, in the order given."""
    meta = _tenant_meta()
    return [organization(t, meta.get(t, {}).get("displayName")) for t in tenant_ids]


def people_page(
    tenant_ids: Sequence[str],
    search: str | None = None,
    *,
    only: str | None = None,
    limit: int = 50,
    offset: int = 0,
    **filters: Any,
) -> dict[str, Any]:
    """``list_people_page`` over ``tenant_ids``, or over ``only`` one of them."""
    return _page(
        "people", people_listing, list_people_page, tenant_ids, only, search, limit, offset, filters
    )


def companies_page(
    tenant_ids: Sequence[str],
    search: str | None = None,
    *,
    only: str | None = None,
    limit: int = 50,
    offset: int = 0,
    **filters: Any,
) -> dict[str, Any]:
    """``list_companies_page`` over ``tenant_ids``, or over ``only`` one of them."""
    return _page(
        "companies",
        companies_listing,
        list_companies_page,
        tenant_ids,
        only,
        search,
        limit,
        offset,
        filters,
    )


def affiliation_roles(tenant_ids: Sequence[str], only: str | None = None) -> dict[str, Any]:
    """``list_affiliation_roles`` with the counts of every tenant added up."""
    counts: dict[str, int] = {}
    found, unreadable = _each(
        [only] if only else tenant_ids, lambda t: list_affiliation_roles(tenant_id=t)
    )
    for roles in found.values():
        for row in roles:
            counts[row["role"]] = counts.get(row["role"], 0) + row["count"]
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return {
        "roles": [{"role": role, "count": count} for role, count in ranked],
        "unreadable": organizations(unreadable),
    }


def _each(
    tenant_ids: Sequence[str], read: Callable[[str], Any]
) -> tuple[dict[str, Any], list[str]]:
    """``read(tenant)`` inside each tenant's scope, and which of them failed."""
    found: dict[str, Any] = {}
    failed: list[str] = []
    error: Exception | None = None
    for tenant_id in dict.fromkeys(tenant_ids):
        try:
            with tenant_scope(tenant_id):
                found[tenant_id] = read(tenant_id)
        except Exception as exc:  # noqa: BLE001 - one organization must not sink the rest
            logger.warning("records of %s not read: %s", tenant_id, type(exc).__name__)
            failed.append(tenant_id)
            error = exc
    if error is not None and not found:
        raise error
    return found, failed


def _page(
    key: str,
    listing: Callable[..., Listing],
    single: Callable[..., dict[str, Any]],
    tenant_ids: Sequence[str],
    only: str | None,
    search: str | None,
    limit: int,
    offset: int,
    filters: dict[str, Any],
) -> dict[str, Any]:
    labels = organizations(tenant_ids)
    by_id = {label["id"]: label for label in labels}
    chosen = [only] if only else list(dict.fromkeys(tenant_ids))
    if len(chosen) == 1:
        with tenant_scope(chosen[0]):
            page = single(search, limit=limit, offset=offset, tenant_id=chosen[0], **filters)
        failed: list[str] = []
        for row in page[key]:
            row["organization"] = by_id[chosen[0]]
    else:
        page, failed = _merged(key, listing, by_id, chosen, search, limit, offset, filters)
    return {**page, "organizations": labels, "unreadable": [by_id[t] for t in failed]}


def _merged(
    key: str,
    listing: Callable[..., Listing],
    by_id: dict[str, dict[str, str]],
    tenant_ids: list[str],
    search: str | None,
    limit: int,
    offset: int,
    filters: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    limit, offset = _bounds(limit, offset)
    if offset + limit > MAX_DEPTH:
        raise TooFarError(f"too far into the list: pages end at row {MAX_DEPTH}")
    lists = {t: listing(search, tenant_id=t, **filters) for t in tenant_ids}
    keys, failed = _each(tenant_ids, lambda t: _read_keys(lists[t], offset + limit))
    order = next(iter(lists.values())).order
    wanted = _first_of_all(
        [(value, row_id, t) for t, (_, found) in keys.items() for value, row_id in found],
        _SORT_TYPES.get(filters.get("sort", ""), "timestamptz"),
        order,
        limit,
        offset,
    )
    ids: dict[str, list[str]] = {}
    for row_id, tenant_id in wanted:
        ids.setdefault(tenant_id, []).append(row_id)
    rows: dict[str, dict[str, Any]] = {}
    if ids:
        full, lost = _each(list(ids), lambda t: _read_rows(lists[t], ids[t]))
        failed += lost
        for tenant_id, found in full.items():
            rows.update({r["id"]: {**r, "organization": by_id[tenant_id]} for r in found})
    total = sum(count for t, (count, _) in keys.items() if t not in failed)
    end = offset + len(wanted)
    page = {
        # A row deleted between the two reads is left out, not shown empty.
        key: [rows[row_id] for row_id, _ in wanted if row_id in rows],
        "total": total,
        "offset": offset,
        "limit": limit,
        "hasMore": end < total and end + limit <= MAX_DEPTH,
    }
    if total > MAX_DEPTH:
        page["depthLimit"] = MAX_DEPTH
    return page, failed


def _read_keys(listing: Listing, limit: int) -> tuple[int, list[tuple[Any, str]]]:
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        total = listing.total(cur)
        return total, listing.keys(cur, limit) if total else []


def _read_rows(listing: Listing, ids: list[str]) -> list[dict[str, Any]]:
    with get_connection() as conn:
        return listing.rows_by_id(conn.cursor(cursor_factory=RealDictCursor), ids)


def _first_of_all(
    keys: list[tuple[Any, str, str]], sort_type: str, order: str, limit: int, offset: int
) -> list[tuple[str, str]]:
    """``(id, tenant)`` of one page of ``keys`` in the order one tenant's list has:
    by the value, blanks last, then by id."""
    if not keys:
        return []
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            f"SELECT n FROM unnest(%s::{sort_type}[], %s::uuid[]) "  # noqa: S608 - constants
            f"WITH ORDINALITY AS k(value, id, n) ORDER BY value {order}, id LIMIT %s OFFSET %s",
            ([k[0] for k in keys], [k[1] for k in keys], limit, offset),
        )
        return [keys[n - 1][1:] for (n,) in cur.fetchall()]
