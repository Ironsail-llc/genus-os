"""Per-user permission enforcement for Genus OS.

Checks whether a user's role permits a given tool call, and resolves
which tenants a user can access based on the tenant hierarchy.

Every tool call must carry a concrete role.  Automated runs use the agent's
explicit ``service_role``; a missing role is denied instead of being treated as
an implicit all-powerful system identity.

Permission rules live in the ``role_permissions`` database table, with
a ``__default__`` tenant providing platform-wide defaults that any
tenant can override.

Evaluation order:
    1. Tenant-specific matching rules (most-specific pattern wins; DENY wins ties)
    2. ``__default__`` matching rules (same specificity rule)
    3. No match → denied (fail-closed for unconfigured roles)

Specificity matters because read-only roles use explicit allow patterns such as
``search_*`` plus a catch-all ``*`` deny.  Treating the catch-all deny as the
first match would accidentally block the entire allowlist.

Hierarchical tenant access resolution:
    Given a user's current tenant and role, determines which tenants they
    can access.  Owner/admin roles get access to child tenants; regular
    users only see their own tenant.

    The hierarchy is read from ``crm_tenants.parent_tenant_id``.
"""

from __future__ import annotations

import fnmatch
import logging
import threading
import time
from typing import Any

from robothor.constants import DEFAULT_TENANT

logger = logging.getLogger(__name__)

#: How long fetched rule rows are reused before the database is read again.
#: Every write path in this process calls ``invalidate_permission_cache()``, so
#: this bounds only changes made from outside it (operator SQL, a migration).
PERMISSION_CACHE_TTL_SECONDS = 5.0

_cache_lock = threading.Lock()
_cache_generation = 0
#: ``(table, tenant_id, role-or-user_id)`` -> ``(rows, generation, fetched_at)``.
_rule_cache: dict[tuple[str, str, str], tuple[list[Any], int, float]] = {}


def _now() -> float:
    return time.monotonic()


def invalidate_permission_cache() -> None:
    """Drop every cached rule set. Call after any write to the permission tables."""
    global _cache_generation
    with _cache_lock:
        _cache_generation += 1
        _rule_cache.clear()


def _cached_rows(key: tuple[str, str, str], sql: str, params: tuple[Any, ...]) -> list[Any]:
    """Rows for one rule-set read, from the cache while fresh.

    A hit touches no connection. A read that raises propagates (and is not
    cached), so the caller still fails closed. The generation is taken before
    the read: a write that invalidates while the read is in flight leaves the
    stale rows unstored.
    """
    with _cache_lock:
        hit = _rule_cache.get(key)
        generation = _cache_generation
        if (
            hit is not None
            and hit[1] == generation
            and _now() - hit[2] < PERMISSION_CACHE_TTL_SECONDS
        ):
            return hit[0]
    from robothor.db.connection import get_connection

    with get_connection(read_only=True) as conn:
        cur = conn.cursor()
        cur.execute(sql, params)
        rows = list(cur.fetchall())
    with _cache_lock:
        if generation == _cache_generation:
            _rule_cache[key] = (rows, generation, _now())
    return rows


def check_tool_permission(
    user_role: str,
    tenant_id: str,
    tool_name: str,
    *,
    user_id: str | None = None,
) -> str | None:
    """Check if a caller is allowed to execute a tool.

    Args:
        user_role: The user's role (viewer, user, admin, owner, service).
            Empty strings are invalid and fail closed.
        tenant_id: The tenant to check permissions for.
        tool_name: The tool being invoked.
        user_id: Optional stable per-user identifier (``agent_runs.user_id``
            semantics — ``user_accounts.id`` for webchat, ``tenant_users.user_id``
            for Telegram). When given, a matching row in ``user_permissions``
            (migration 086) is evaluated FIRST and wins outright — allow or
            deny — over the role-level rules below. Omitted (the pre-Task-5
            call shape) or empty, the user_permissions lookup is skipped
            entirely: every existing caller is unaffected.

    Returns:
        Denial reason string, or None if allowed.
    """
    if not user_role:
        return "Missing execution role — access denied"

    try:
        if user_id:
            # Most-specific per-user override wins outright, before role
            # rules are even considered — same specificity metric as the
            # role-level evaluation below (exact > glob > catch-all;
            # deny wins a true tie).
            user_rules = _cached_rows(
                ("user_permissions", tenant_id, user_id),
                """
                SELECT tool_pattern, access
                FROM user_permissions
                WHERE tenant_id = %s AND user_id = %s
                """,
                (tenant_id, user_id),
            )
            matching_user = [
                (pattern, access)
                for pattern, access in user_rules
                if fnmatch.fnmatch(tool_name, pattern)
            ]
            if matching_user:
                pattern, access = max(
                    matching_user,
                    key=lambda rule: (
                        rule[0] == tool_name,
                        sum(character not in "*?[]" for character in rule[0]),
                        rule[1] == "deny",
                    ),
                )
                if access == "deny":
                    return (
                        f"User '{user_id}' denied '{tool_name}' (user override pattern: {pattern})"
                    )
                return None

        # Fetch both policy levels.  Precedence is evaluated below rather
        # than delegated to SQL ordering because pattern specificity must
        # beat a catch-all rule of the opposite access type.
        rules = _cached_rows(
            ("role_permissions", tenant_id, user_role),
            """
            SELECT tool_pattern, access, tenant_id
            FROM role_permissions
            WHERE role = %s AND tenant_id IN (%s, '__default__')
            """,
            (user_role, tenant_id),
        )

        if not rules:
            return f"No permission rules for role '{user_role}' — access denied"

        # Evaluate tenant-specific policy before platform defaults.  Within a
        # level, choose the most-specific glob; an exact/specific allow can
        # therefore carve permitted operations out of a catch-all deny while
        # an equally specific deny remains authoritative.
        for policy_tenant in (tenant_id, "__default__"):
            matching = [
                (pattern, access)
                for pattern, access, rule_tenant in rules
                if rule_tenant == policy_tenant and fnmatch.fnmatch(tool_name, pattern)
            ]
            if not matching:
                continue
            pattern, access = max(
                matching,
                key=lambda rule: (
                    rule[0] == tool_name,
                    sum(character not in "*?[]" for character in rule[0]),
                    rule[1] == "deny",
                ),
            )
            if access == "deny":
                return f"Role '{user_role}' denied '{tool_name}' (pattern: {pattern})"
            return None

        return f"No permission rule matched for role '{user_role}' on '{tool_name}' — access denied"

    except Exception:
        logger.warning("Permission check failed — denying access", exc_info=True)
        return "Permission check unavailable — access denied"


def classify_system_tool_access(
    service_role: str,
    tenant_id: str,
    tool_name: str,
    mode: str,
) -> tuple[str, str | None]:
    """Decide what to do with a SYSTEM-run (cron/hook/heartbeat) tool call.

    Interactive runs are gated by the dispatch ``user_role`` check; system runs
    have no interactive user, so this applies the agent's ``service_role`` under
    the ``rbac_enforcement_mode`` ladder.

    Returns ``(action, reason)`` where action is:
      * ``"allow"`` — permitted (or mode is off — no check performed)
      * ``"block"`` — denied AND mode is ``enforce`` (caller blocks the tool)
      * ``"observe"`` — denied but mode is ``observe``/``alert`` (caller logs
        the would-deny and ALLOWS the tool, preserving behavior)
    """
    if mode == "off":
        return ("allow", None)
    reason = check_tool_permission(service_role, tenant_id, tool_name)
    if reason is None:
        return ("allow", None)
    if mode == "enforce":
        return ("block", reason)
    return ("observe", reason)


def _read_child_tenants(tenant_id: str) -> list[str]:
    """Direct child tenant IDs from the CRM database. Raises when it cannot be read."""
    from robothor.crm.dal import list_tenants

    children: list[dict[str, Any]] = list_tenants(parent_id=tenant_id, active_only=True)
    return [t["id"] for t in children if "id" in t]


def _get_child_tenants(tenant_id: str) -> list[str]:
    """Return direct child tenant IDs from the CRM database.

    Returns an empty list if the DB is unavailable or the tenant has
    no children — callers always degrade gracefully.
    """
    try:
        return _read_child_tenants(tenant_id)
    except Exception:
        logger.debug("Could not fetch child tenants for %s", tenant_id, exc_info=True)
        return []


def resolve_accessible_tenants(
    tenant_id: str,
    user_role: str | None = None,
    *,
    max_depth: int = 3,
    strict: bool = False,
) -> tuple[str, ...]:
    """Return the tuple of tenant IDs a user may access.

    Rules:
        - Every user can access their own ``tenant_id``.
        - ``owner`` and ``admin`` roles additionally get all descendant
          tenants (children, grandchildren, ...) up to *max_depth* levels.
        - Other roles (``member``, ``viewer``, ``None``) only see their
          own tenant.

    Args:
        tenant_id: The user's home tenant.
        user_role: Role string (``"owner"``, ``"admin"``, ``"member"``,
            ``"viewer"``, or ``None``).
        max_depth: Maximum hierarchy depth to traverse (safety cap).
        strict: Raise when the hierarchy cannot be read, instead of answering
            with the part that could. For a caller that tells a person "this is
            everything", as opposed to one that decides what is allowed.

    Returns:
        A tuple of tenant ID strings, always containing at least
        ``tenant_id`` itself.
    """
    if not tenant_id:
        return (DEFAULT_TENANT,)

    accessible = [tenant_id]

    if user_role not in ("owner", "admin"):
        return tuple(accessible)

    # BFS traversal of child tenants
    queue = [tenant_id]
    depth = 0
    try:
        while queue and depth < max_depth:
            next_level: list[str] = []
            for parent in queue:
                children = _read_child_tenants(parent) if strict else _get_child_tenants(parent)
                for child in children:
                    if child not in accessible:
                        accessible.append(child)
                        next_level.append(child)
            queue = next_level
            depth += 1
    except Exception:
        if strict:
            raise
        logger.debug("Tenant hierarchy traversal failed, using partial results", exc_info=True)

    return tuple(accessible)


def seed_default_permissions() -> None:
    """Insert platform-default role permissions if not already present.

    Called during migrations or first boot.  Uses ``__default__`` as the
    tenant_id so rules apply to all tenants unless overridden.
    """
    from robothor.db.connection import get_connection

    defaults: list[tuple[str, str, str]] = [
        ("viewer", "search_*", "allow"),
        ("viewer", "get_*", "allow"),
        ("viewer", "list_*", "allow"),
        # Read-only CRM lookups outside the get_/list_/search_ patterns
        # (migration 197). Exact names: never a find_* pattern.
        ("viewer", "find_company_by_identifier", "allow"),
        ("viewer", "find_person_by_identifier", "allow"),
        ("viewer", "memory_block_read", "allow"),
        ("viewer", "memory_block_list", "allow"),
        ("viewer", "*", "deny"),
        # service: system/cron/heartbeat runs (no interactive user). Explicitly
        # allow all by default; operators can replace this with narrower rules.
        ("service", "*", "allow"),
        # user: full access
        ("user", "*", "allow"),
        # member: canonical human role used by account-backed sessions
        ("member", "*", "allow"),
        # admin: full access
        ("admin", "*", "allow"),
        # owner: full access
        ("owner", "*", "allow"),
    ]

    with get_connection() as conn:
        cur = conn.cursor()
        for role, pattern, access in defaults:
            cur.execute(
                """
                INSERT INTO role_permissions (tenant_id, role, tool_pattern, access)
                VALUES ('__default__', %s, %s, %s)
                ON CONFLICT (tenant_id, role, tool_pattern) DO NOTHING
                """,
                (role, pattern, access),
            )
    invalidate_permission_cache()
