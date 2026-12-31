"""Paged, filtered reads of people and companies for the Records screen.

``dal.list_people`` and ``dal.list_companies`` answer an agent's question: the
first few matches. A person browsing thousands of rows needs the total, stable
pages, filters and an order, all decided by the database. Those live here, next
to the DAL and with its rules: every query names the tenant, only live rows
count, and values are always parameters.

A person is linked to a company by an active affiliation or by the company on
their own row (``crm_people.company_id``); both count, everywhere here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from psycopg2.extras import RealDictCursor

from robothor.constants import DEFAULT_TENANT
from robothor.crm.dal import CONTACT_ACTIVITY
from robothor.crm.models import company_to_dict, person_to_dict
from robothor.db.connection import get_connection

if TYPE_CHECKING:
    from collections.abc import Callable

MAX_PAGE = 200

#: What counts as activity with a person: something that has happened (a booked
#: meeting is filed under the time it will start), and not the instance's own work.
_HAPPENED = "t.occurred_at <= now() AND t.activity_type NOT IN ('agent_run', 'memory_fact')"


def activity_sql(contact_only: bool) -> str:
    """What counts as activity (alias ``t``) for a caller: ``contact_only`` is for
    one who may not read assistant chats."""
    return _HAPPENED + (f" AND {CONTACT_ACTIVITY}" if contact_only else "")


#: Sort key -> (ORDER BY expression, default direction). The only SQL a caller chooses.
_PEOPLE_SORTS = {
    "name": ("lower(concat_ws(' ', nullif(p.first_name, ''), nullif(p.last_name, '')))", "asc"),
    "company": ("shown.company", "asc"),
    "lastActivity": ("activity.last_at", "desc"),
    "updated": ("p.updated_at", "desc"),
    "created": ("p.created_at", "desc"),
}
_COMPANY_SORTS = {
    "name": ("lower(c.name)", "asc"),
    "people": ("coalesce(linked.people_count, 0)", "desc"),
    "updated": ("c.updated_at", "desc"),
    "created": ("c.created_at", "desc"),
}
PEOPLE_SORTS = frozenset(_PEOPLE_SORTS)
COMPANY_SORTS = frozenset(_COMPANY_SORTS)

#: Live, active links of person ``p``; both ends in the person's own tenant.
ACTIVE_LINK = """
    FROM crm_affiliations a
    JOIN crm_companies ac ON ac.id = a.company_id AND ac.tenant_id = a.tenant_id
                         AND ac.deleted_at IS NULL
    WHERE a.tenant_id = p.tenant_id AND a.person_id = p.id AND a.is_active
"""

PEOPLE_TABLES = """crm_people p
    LEFT JOIN crm_companies c ON c.id = p.company_id AND c.tenant_id = p.tenant_id
                             AND c.deleted_at IS NULL
"""
_PEOPLE_FROM = f" FROM {PEOPLE_TABLES}"

#: A person linked to no company, in either way.
UNLINKED = f"(c.id IS NULL AND NOT EXISTS (SELECT 1 {ACTIVE_LINK}))"  # noqa: S608 - constants
#: The first company the list shows for a person, else the one on their row.
SHOWN_COMPANY = f"coalesce((SELECT min(lower(ac.name)) {ACTIVE_LINK}), lower(c.name))"  # noqa: S608
#: One word of a search, once ``{word}`` is a parameter.
PEOPLE_SEARCH = (
    "(concat_ws(' ', p.first_name, p.last_name, p.email, p.phone, p.job_title, c.name) "
    f"ILIKE {{word}} OR EXISTS (SELECT 1 {ACTIVE_LINK} AND ac.name ILIKE {{word}}))"  # noqa: S608
)

COMPANY_TABLES = """crm_companies c
    LEFT JOIN crm_companies parent ON parent.id = c.parent_company_id
                                  AND parent.tenant_id = c.tenant_id
                                  AND parent.deleted_at IS NULL
"""
_COMPANY_FROM = f" FROM {COMPANY_TABLES}"
COMPANY_SEARCH = "concat_ws(' ', c.name, c.domain_name, c.address_city, parent.name) ILIKE {word}"

#: Who is linked to which company, each pair once. The two kinds of link are read
#: apart and joined, because an OR across them can use no index.
_LINKED_PEOPLE = """
    SELECT r.company_id, r.id AS person_id FROM crm_people r
     WHERE r.tenant_id = %(tenant)s AND r.deleted_at IS NULL AND r.company_id IS NOT NULL
    UNION
    SELECT a.company_id, a.person_id FROM crm_affiliations a
      JOIN crm_people r ON r.id = a.person_id AND r.tenant_id = a.tenant_id
                       AND r.deleted_at IS NULL
     WHERE a.tenant_id = %(tenant)s AND a.is_active
"""

#: How many people each company has, counted once for the tenant and not per row.
PEOPLE_COUNT = f"""
    LEFT JOIN (SELECT company_id, count(*) AS people_count FROM ({_LINKED_PEOPLE}) pairs
               GROUP BY company_id) linked ON linked.company_id = c.id
"""  # noqa: S608 - constants only


def _order(sorts: dict[str, tuple[str, str]], sort: str, direction: str | None) -> tuple[str, str]:
    """The sort expression and how it runs."""
    if sort not in sorts:
        raise ValueError(f"unknown sort {sort!r}")
    column, default = sorts[sort]
    chosen = direction or default
    if chosen not in {"asc", "desc"}:
        raise ValueError(f"unknown sort direction {chosen!r}")
    return column, f"{chosen.upper()} NULLS LAST"


def search_patterns(search: str | None) -> list[str]:
    """One LIKE pattern per word, with the wildcards the person typed escaped."""
    words = (search or "").split()[:8]
    return [
        "%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for w in words
    ]


def _page(
    key: str, rows: list[dict[str, Any]], total: int, limit: int, offset: int
) -> dict[str, Any]:
    return {
        key: rows,
        "total": total,
        "offset": offset,
        "limit": limit,
        "hasMore": offset + len(rows) < total,
    }


def _bounds(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(int(limit), MAX_PAGE)), max(0, int(offset))


@dataclass(frozen=True)
class Listing:
    """One tenant's filtered, ordered list as SQL, before any page is taken.

    ``list_people_page`` and ``list_companies_page`` read a page of it;
    ``robothor.tenancy.records`` reads the first keys of several, one tenant at
    a time, to put them in one order.
    """

    tenant_id: str
    id: str
    columns: str
    #: The tables to count from, and the same with what the columns and orders need.
    counted: str
    tables: str
    where: str
    sort: str
    order: str
    params: dict[str, Any]
    #: Rows as the API answers them.
    dress: Callable[[Any, str, list[dict[str, Any]]], list[dict[str, Any]]]

    def total(self, cur: Any) -> int:
        cur.execute(f"SELECT count(*) AS n {self.counted}{self.where}", self.params)  # noqa: S608
        return int(cur.fetchone()["n"])

    def rows(self, cur: Any, limit: int, offset: int) -> list[dict[str, Any]]:
        return self._read(
            cur,
            f"{self.columns} {self.tables} {self.where} ORDER BY {self.sort} {self.order}, "
            f"{self.id} LIMIT %(limit)s OFFSET %(offset)s",
            limit=limit,
            offset=offset,
        )

    def keys(self, cur: Any, limit: int) -> list[tuple[Any, str]]:
        """The sort value and id of the first ``limit`` rows, in order."""
        cur.execute(
            f"SELECT {self.sort} AS sort_value, {self.id} AS id {self.tables} {self.where} "  # noqa: S608
            f"ORDER BY {self.sort} {self.order}, {self.id} LIMIT %(limit)s",
            {**self.params, "limit": limit},
        )
        return [(r["sort_value"], str(r["id"])) for r in cur.fetchall()]

    def rows_by_id(self, cur: Any, ids: list[str]) -> list[dict[str, Any]]:
        return self._read(
            cur,
            f"{self.columns} {self.tables} {self.where} AND {self.id} = ANY(%(ids)s::uuid[])",
            ids=ids,
        )

    def _read(self, cur: Any, sql: str, **more: Any) -> list[dict[str, Any]]:
        cur.execute(f"SELECT {sql}", {**self.params, **more})  # noqa: S608 - constants only
        return self.dress(cur, self.tenant_id, [dict(r) for r in cur.fetchall()])


def _read_page(key: str, listing: Listing, limit: int, offset: int) -> dict[str, Any]:
    limit, offset = _bounds(limit, offset)
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        total = listing.total(cur)
        rows = listing.rows(cur, limit, offset)
    return _page(key, rows, total, limit, offset)


def people_listing(
    search: str | None = None,
    *,
    role: str | None = None,
    company_id: str | None = None,
    unaffiliated: bool = False,
    active_within_days: int | None = None,
    do_not_contact: bool | None = None,
    sort: str = "updated",
    direction: str | None = None,
    contact_only: bool = False,
    tenant_id: str = DEFAULT_TENANT,
) -> Listing:
    """The people :func:`list_people_page` pages through, with its filters."""
    column, order = _order(_PEOPLE_SORTS, sort, direction)
    counts = activity_sql(contact_only)
    where = ["p.tenant_id = %(tenant)s", "p.deleted_at IS NULL"]
    params: dict[str, Any] = {"tenant": tenant_id}
    for i, pattern in enumerate(search_patterns(search)):
        params[f"word{i}"] = pattern
        where.append(PEOPLE_SEARCH.format(word=f"%(word{i})s"))
    role = (role or "").strip().lower() or None
    if role:
        params["role"] = role
        at_company = " AND a.company_id = %(company)s" if company_id else ""
        where.append(f"EXISTS (SELECT 1 {ACTIVE_LINK} AND a.role = %(role)s{at_company})")
    elif company_id:
        where.append(
            f"(p.company_id = %(company)s "
            f"OR EXISTS (SELECT 1 {ACTIVE_LINK} AND a.company_id = %(company)s))"
        )
    if company_id:
        params["company"] = str(company_id)
    if unaffiliated:
        where.append(UNLINKED)
    if do_not_contact is not None:
        where.append("p.do_not_contact = %(opted_out)s")
        params["opted_out"] = do_not_contact
    if active_within_days is not None:
        where.append(
            "EXISTS (SELECT 1 FROM timeline_activity t WHERE t.tenant_id = p.tenant_id "
            f"AND t.person_id = p.id AND {counts} "
            "AND t.occurred_at >= now() - make_interval(days => %(days)s))"
        )
        params["days"] = int(active_within_days)
    activity = (
        "LEFT JOIN LATERAL (SELECT max(t.occurred_at) AS last_at FROM timeline_activity t "
        "WHERE t.tenant_id = p.tenant_id AND t.person_id = p.id "
        f"AND {counts}) activity ON true "
        f"LEFT JOIN LATERAL (SELECT {SHOWN_COMPANY} AS company) shown ON true"
    )
    return Listing(
        tenant_id=tenant_id,
        id="p.id",
        columns="p.*, c.id AS company_id, c.name AS company_name, activity.last_at",
        counted=_PEOPLE_FROM,
        tables=f"{_PEOPLE_FROM} {activity}",
        where=" WHERE " + " AND ".join(where),
        sort=column,
        order=order,
        params=params,
        dress=_people_rows,
    )


def list_people_page(
    search: str | None = None,
    *,
    limit: int = 50,
    offset: int = 0,
    tenant_id: str = DEFAULT_TENANT,
    **filters: Any,
) -> dict[str, Any]:
    """One page of people with the total; ``filters`` are :func:`people_listing`'s.

    ``role`` with ``company_id`` means that role at that company. ``unaffiliated``
    keeps people linked to no company. ``contact_only`` is for a caller who may
    not read assistant chats: those count neither as recent activity nor towards
    ``lastActivityAt``. Raises ``ValueError`` for an unknown sort.
    """
    listing = people_listing(search, tenant_id=tenant_id, **filters)
    return _read_page("people", listing, limit, offset)


def _people_rows(cur: Any, tenant_id: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ids = [str(r["id"]) for r in rows]
    links = _links(cur, tenant_id, ids)
    repeated = _repeated_people(cur, tenant_id, ids)
    return [
        {
            **person_to_dict(row),
            "affiliations": links.get(str(row["id"]), []),
            "lastActivityAt": row["last_at"].isoformat() if row["last_at"] else None,
            "possibleDuplicate": str(row["id"]) in repeated,
        }
        for row in rows
    ]


def _links(cur: Any, tenant_id: str, person_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    if not person_ids:
        return {}
    cur.execute(
        "SELECT p.id, a.company_id, ac.name, a.role FROM crm_people p "
        "JOIN crm_affiliations a ON a.tenant_id = p.tenant_id AND a.person_id = p.id "
        "AND a.is_active JOIN crm_companies ac ON ac.id = a.company_id "
        "AND ac.tenant_id = a.tenant_id AND ac.deleted_at IS NULL "
        "WHERE p.tenant_id = %s AND p.id = ANY(%s::uuid[]) ORDER BY lower(ac.name), a.role",
        (tenant_id, person_ids),
    )
    out: dict[str, list[dict[str, Any]]] = {}
    for row in cur.fetchall():
        out.setdefault(str(row["id"]), []).append(
            {
                "companyId": str(row["company_id"]),
                "companyName": row["name"] or "",
                "role": row["role"],
            }
        )
    return out


# ── Possible duplicates ──────────────────────────────────────────────────────
#
# The same address, or the same first AND last name. A first name alone or a
# shared office phone would flag half a clinic. A hint for a person to check;
# nothing is merged from it.

_PERSON_MATCH = {
    "email": "nullif(lower(btrim({t}.email)), '')",
    "name": (
        "CASE WHEN btrim({t}.first_name) <> '' AND btrim({t}.last_name) <> '' "
        "THEN lower(btrim({t}.first_name) || ' ' || btrim({t}.last_name)) END"
    ),
}
_COMPANY_MATCH = {"name": "nullif(lower(btrim({t}.name)), '')"}


def _repeated_people(cur: Any, tenant_id: str, ids: list[str]) -> set[str]:
    return _repeated(cur, "crm_people", _PERSON_MATCH, tenant_id, ids)


def _repeated(
    cur: Any, table: str, match: dict[str, str], tenant_id: str, ids: list[str]
) -> set[str]:
    """Which of ``ids`` share a match key with another live row, in one scan per key."""
    found: set[str] = set()
    if not ids:
        return found
    for template in match.values():
        key = template.format(t="r")
        cur.execute(
            f"SELECT id FROM (SELECT r.id, {key} AS k, "  # noqa: S608 - constants above
            f"count(*) OVER (PARTITION BY {key}) AS n FROM {table} r "
            "WHERE r.tenant_id = %s AND r.deleted_at IS NULL) keyed "
            "WHERE k IS NOT NULL AND n > 1 AND id = ANY(%s::uuid[])",
            (tenant_id, ids),
        )
        found.update(str(row["id"]) for row in cur.fetchall())
    return found


def find_possible_duplicates(
    kind: Literal["person", "company"], record_id: str, *, tenant_id: str = DEFAULT_TENANT
) -> list[dict[str, Any]]:
    """Up to 20 live records that look like this one, each with the reasons why."""
    table, match, name = (
        ("crm_people", _PERSON_MATCH, "concat_ws(' ', o.first_name, o.last_name)")
        if kind == "person"
        else ("crm_companies", _COMPANY_MATCH, "o.name")
    )
    same = {why: f"({t.format(t='o')} = {t.format(t='r')})" for why, t in match.items()}
    flags = ", ".join(f"coalesce({test}, false) AS same_{why}" for why, test in same.items())
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            f"SELECT o.id, {name} AS name, {flags} FROM {table} r "  # noqa: S608 - constants
            f"JOIN {table} o ON o.tenant_id = r.tenant_id AND o.id <> r.id "
            f"AND o.deleted_at IS NULL AND ({' OR '.join(same.values())}) "
            "WHERE r.tenant_id = %s AND r.id = %s AND r.deleted_at IS NULL "
            "ORDER BY o.created_at, o.id LIMIT 20",
            (tenant_id, str(record_id)),
        )
        return [
            {
                "id": str(row["id"]),
                "name": row["name"] or "",
                "reasons": [why for why in same if row[f"same_{why}"]],
            }
            for row in cur.fetchall()
        ]


# ── Companies ────────────────────────────────────────────────────────────────


def companies_listing(
    search: str | None = None,
    *,
    without_people: bool = False,
    sort: str = "updated",
    direction: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> Listing:
    """The companies :func:`list_companies_page` pages through, with its filters."""
    column, order = _order(_COMPANY_SORTS, sort, direction)
    where = ["c.tenant_id = %(tenant)s", "c.deleted_at IS NULL"]
    params: dict[str, Any] = {"tenant": tenant_id}
    for i, pattern in enumerate(search_patterns(search)):
        params[f"word{i}"] = pattern
        where.append(COMPANY_SEARCH.format(word=f"%(word{i})s"))
    if without_people:
        where.append("linked.people_count IS NULL")
    return Listing(
        tenant_id=tenant_id,
        id="c.id",
        columns="c.*, parent.name AS parent_name, linked.people_count",
        counted=_COMPANY_FROM + (PEOPLE_COUNT if without_people else ""),
        tables=f"{_COMPANY_FROM} {PEOPLE_COUNT}",
        where=" WHERE " + " AND ".join(where),
        sort=column,
        order=order,
        params=params,
        dress=_company_rows,
    )


def list_companies_page(
    search: str | None = None,
    *,
    limit: int = 50,
    offset: int = 0,
    tenant_id: str = DEFAULT_TENANT,
    **filters: Any,
) -> dict[str, Any]:
    """One page of companies with the total, each with its parent and how many
    people; ``filters`` are :func:`companies_listing`'s."""
    listing = companies_listing(search, tenant_id=tenant_id, **filters)
    return _read_page("companies", listing, limit, offset)


def _company_rows(cur: Any, tenant_id: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    repeated = _repeated(
        cur, "crm_companies", _COMPANY_MATCH, tenant_id, [str(r["id"]) for r in rows]
    )
    return [
        {
            **company_to_dict(row),
            "parentName": row["parent_name"],
            "peopleCount": int(row["people_count"] or 0),
            "possibleDuplicate": str(row["id"]) in repeated,
        }
        for row in rows
    ]


def list_affiliation_roles(*, tenant_id: str = DEFAULT_TENANT) -> list[dict[str, Any]]:
    """The roles people hold today, most common first: the choices of the role filter."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT a.role, count(DISTINCT a.person_id) AS n FROM crm_affiliations a "
            "JOIN crm_people p ON p.id = a.person_id AND p.tenant_id = a.tenant_id "
            "AND p.deleted_at IS NULL "
            "JOIN crm_companies c ON c.id = a.company_id AND c.tenant_id = a.tenant_id "
            "AND c.deleted_at IS NULL "
            "WHERE a.tenant_id = %s AND a.is_active GROUP BY a.role ORDER BY n DESC, a.role",
            (tenant_id,),
        )
        return [{"role": r["role"], "count": int(r["n"])} for r in cur.fetchall()]


def get_company_timeline(
    company_id: str,
    *,
    limit: int = 50,
    contact_only: bool = False,
    tenant_id: str = DEFAULT_TENANT,
) -> list[dict[str, Any]]:
    """What happened with the people linked to a company today, newest first."""
    kept = f"AND {CONTACT_ACTIVITY}" if contact_only else ""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            f"""
            SELECT t.id, t.occurred_at, t.activity_type, t.source_table, t.source_id, t.channel,
                   t.direction, t.title, t.snippet, t.agent_id, t.metadata, t.person_id,
                   concat_ws(' ', nullif(p.first_name, ''), nullif(p.last_name, '')) AS person_name
              FROM timeline_activity t
              JOIN crm_people p ON p.id = t.person_id AND p.tenant_id = t.tenant_id
                               AND p.deleted_at IS NULL
             WHERE t.tenant_id = %(tenant)s {kept}
               AND t.person_id IN (SELECT person_id FROM ({_LINKED_PEOPLE}) pairs
                                    WHERE company_id = %(company)s)
             ORDER BY t.occurred_at DESC, t.id DESC
             LIMIT %(limit)s
            """,  # noqa: S608 - constants only
            {
                "tenant": tenant_id,
                "company": str(company_id),
                "limit": limit,
            },
        )
        return [dict(r) for r in cur.fetchall()]


def get_company_tasks(
    company_id: str, *, limit: int = 100, tenant_id: str = DEFAULT_TENANT
) -> list[dict[str, Any]]:
    """Tasks filed under the company itself, in the shape of ``get_person_tasks``."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            "SELECT id, title, body, status, due_at, created_at, updated_at FROM crm_tasks "
            "WHERE tenant_id = %s AND company_id = %s AND deleted_at IS NULL "
            "ORDER BY updated_at DESC LIMIT %s",
            (tenant_id, str(company_id), limit),
        )
        return [dict(r) for r in cur.fetchall()]
