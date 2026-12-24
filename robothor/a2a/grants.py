"""Multi-tenant A2A handoff grant policy engine and CRUD.

Every cross-tenant A2A handoff (``parent_to_child``, ``child_to_parent``, or
``sibling``) is denied by default unless an explicit, active row in
``tenant_handoff_grants`` authorizes the caller agent, target agent, optional
skill, data classification, attestations, attendance mode, and sliding-window
RPM budget.

All database functions here are synchronous; async callers MUST run them via
``asyncio.to_thread(...)``.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

import jsonschema
import psycopg2.extras

from robothor.db.connection import get_connection
from robothor.tenancy.root_shell import root_shell_refusal, tenant_ancestry

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable
    from datetime import datetime

#: Scope required on engine->bridge service tokens for cross-cell A2A calls.
SCOPE_A2A_BRIDGE = "a2a:bridge"

#: Maximum cross-cell hop count before loop-guard refuses forwarding.
MAX_A2A_HOPS = 3

#: Allowed grant topology directions.
VALID_DIRECTIONS: frozenset[str] = frozenset({"parent_to_child", "child_to_parent", "sibling"})

#: Allowed data classification levels for cross-tenant handoffs.
VALID_CLASSIFICATIONS: frozenset[str] = frozenset({"phi", "non_phi"})

#: Visibilities permitted for cross-tenant org A2A discovery and inbound calls.
CROSS_TENANT_VISIBILITIES: frozenset[str] = frozenset({"org", "federated", "federation", "public"})

_GLOB_CHARS: frozenset[str] = frozenset({"*", "?", "[", "]"})
_RATE_WINDOW_SECONDS = 60.0

_rate_lock = threading.Lock()
_rate_buckets: dict[str, deque[float]] = {}


class HandoffGrantError(ValueError):
    """Raised when a handoff grant specification, topology, or authority check fails."""


@dataclass(frozen=True)
class HandoffGrant:
    """One row of ``tenant_handoff_grants``."""

    id: str
    from_tenant_id: str
    to_tenant_id: str
    direction: str
    allowed_caller_agents: tuple[str, ...]
    allowed_target_agents: tuple[str, ...]
    allowed_skills: tuple[str, ...] = ()
    data_classification: str = "non_phi"
    input_schema: dict[str, Any] | None = None
    reply_schema: dict[str, Any] | None = None
    allow_input_required: bool = False
    required_attestations: tuple[str, ...] = ()
    allow_unattended: bool = False
    max_rpm: int = 30
    active: bool = True
    created_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a plain JSON-compatible dict."""
        return {
            "id": self.id,
            "from_tenant_id": self.from_tenant_id,
            "to_tenant_id": self.to_tenant_id,
            "direction": self.direction,
            "allowed_caller_agents": list(self.allowed_caller_agents),
            "allowed_target_agents": list(self.allowed_target_agents),
            "allowed_skills": list(self.allowed_skills),
            "data_classification": self.data_classification,
            "input_schema": self.input_schema,
            "reply_schema": self.reply_schema,
            "allow_input_required": self.allow_input_required,
            "required_attestations": list(self.required_attestations),
            "allow_unattended": self.allow_unattended,
            "max_rpm": self.max_rpm,
            "active": self.active,
            "created_by": self.created_by,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class HandoffDecision(NamedTuple):
    """Structured outcome of :func:`evaluate_handoff`."""

    allowed: bool
    reason: str
    grant: HandoffGrant | None


def _monotonic() -> float:
    return time.monotonic()


def reset_rate_limiter() -> None:
    """Test hook — clear all per-grant RPM buckets."""
    with _rate_lock:
        _rate_buckets.clear()


def _consume_rpm_slot(grant_id: str, max_rpm: int) -> bool:
    """Sliding-window 60s rate limit per grant. Returns True when within budget."""
    now = _monotonic()
    cutoff = now - _RATE_WINDOW_SECONDS
    with _rate_lock:
        bucket = _rate_buckets.setdefault(grant_id, deque())
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= max_rpm:
            return False
        bucket.append(now)
        return True


def _clean_allowlist(
    values: Iterable[str],
    field_name: str,
    *,
    allow_empty: bool = False,
) -> tuple[str, ...]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in values:
        item = str(raw).strip()
        if not item:
            continue
        if any(ch in _GLOB_CHARS for ch in item):
            raise HandoffGrantError(
                f"{field_name} entry {item!r} must not contain wildcard/glob characters (*, ?, [, ])"
            )
        if item not in seen:
            seen.add(item)
            cleaned.append(item)
    if not cleaned and not allow_empty:
        raise HandoffGrantError(f"{field_name} must contain at least one explicit identifier")
    return tuple(cleaned)


def _assert_closed_objects(node: Any, path: str) -> None:
    """Recursively verify every object schema sets ``additionalProperties: false``."""
    if not isinstance(node, dict):
        return
    node_type = node.get("type")
    is_object = (
        node_type == "object"
        or (isinstance(node_type, list) and "object" in node_type)
        or "properties" in node
        or "patternProperties" in node
    )
    if is_object and node.get("additionalProperties") is not False:
        raise HandoffGrantError(
            f"{path} for 'non_phi' grant must set 'additionalProperties': false"
        )
    for map_key in ("properties", "patternProperties", "$defs", "definitions"):
        mapping = node.get(map_key)
        if isinstance(mapping, dict):
            for k, sub in mapping.items():
                _assert_closed_objects(sub, f"{path}.{map_key}.{k}")
    items = node.get("items")
    if isinstance(items, dict):
        _assert_closed_objects(items, f"{path}.items")
    elif isinstance(items, list):
        for idx, sub in enumerate(items):
            _assert_closed_objects(sub, f"{path}.items[{idx}]")
    for list_key in ("prefixItems", "anyOf", "oneOf", "allOf"):
        entries = node.get(list_key)
        if isinstance(entries, list):
            for idx, sub in enumerate(entries):
                _assert_closed_objects(sub, f"{path}.{list_key}[{idx}]")


def _format_schema_violation(exc: jsonschema.ValidationError) -> str:
    """Format a value-free schema violation strictly from the trusted schema path.

    Never echoes untrusted payload values or keys so rejected data from regulated
    tenants cannot leak into HTTP 422 responses or ``audit_log`` entries.
    """
    schema_loc = ".".join(str(part) for part in exc.schema_path) or "$"
    rule = str(exc.validator or "schema")
    return f"rule={rule} schema_path={schema_loc}"


def _validate_json_schema(
    schema: Any,
    field_name: str,
    *,
    require_closed: bool,
) -> dict[str, Any] | None:
    if schema is None:
        return None
    if not isinstance(schema, dict):
        raise HandoffGrantError(f"{field_name} must be a JSON Schema object")
    try:
        jsonschema.Draft202012Validator.check_schema(schema)
    except jsonschema.SchemaError as exc:
        raise HandoffGrantError(
            f"{field_name} is not a valid Draft 2020-12 JSON Schema: {exc.message}"
        ) from None
    if require_closed:
        if schema.get("type") != "object":
            raise HandoffGrantError(
                f"{field_name} for 'non_phi' grant must set top-level 'type': 'object'"
            )
        _assert_closed_objects(schema, field_name)
    return schema


def validate_grant_spec(
    *,
    from_tenant_id: str,
    to_tenant_id: str,
    direction: str,
    allowed_caller_agents: Iterable[str],
    allowed_target_agents: Iterable[str],
    allowed_skills: Iterable[str] = (),
    data_classification: str = "non_phi",
    input_schema: dict[str, Any] | None = None,
    reply_schema: dict[str, Any] | None = None,
    allow_input_required: bool = False,
    required_attestations: Iterable[str] = (),
    max_rpm: int = 30,
) -> dict[str, Any]:
    """Validate and normalize grant fields prior to DB topology & write checks."""
    src = str(from_tenant_id or "").strip()
    dst = str(to_tenant_id or "").strip()
    if not src or not dst:
        raise HandoffGrantError("from_tenant_id and to_tenant_id are required")
    if src == dst:
        raise HandoffGrantError("self-grant is not permitted (from_tenant_id == to_tenant_id)")

    dir_norm = str(direction or "").strip()
    if dir_norm not in VALID_DIRECTIONS:
        raise HandoffGrantError(
            f"invalid direction {dir_norm!r}; expected one of {sorted(VALID_DIRECTIONS)}"
        )

    cls_norm = str(data_classification or "non_phi").strip().lower()
    if cls_norm not in VALID_CLASSIFICATIONS:
        raise HandoffGrantError(
            f"invalid data_classification {cls_norm!r}; "
            f"expected one of {sorted(VALID_CLASSIFICATIONS)}"
        )

    if not isinstance(max_rpm, int) or isinstance(max_rpm, bool) or max_rpm <= 0:
        raise HandoffGrantError("max_rpm must be a positive integer")

    callers = _clean_allowlist(allowed_caller_agents, "allowed_caller_agents", allow_empty=False)
    targets = _clean_allowlist(allowed_target_agents, "allowed_target_agents", allow_empty=False)
    skills = _clean_allowlist(allowed_skills, "allowed_skills", allow_empty=True)
    attestations = _clean_allowlist(
        required_attestations, "required_attestations", allow_empty=True
    )

    if cls_norm == "non_phi" and input_schema is None:
        raise HandoffGrantError(
            "non_phi grants require a closed input_schema (with additionalProperties: false)"
        )
    if cls_norm == "non_phi" and allow_input_required and reply_schema is None:
        raise HandoffGrantError(
            "non_phi grants with allow_input_required require a closed reply_schema"
        )

    require_closed = cls_norm == "non_phi"
    checked_input_schema = _validate_json_schema(
        input_schema, "input_schema", require_closed=require_closed
    )
    checked_reply_schema = _validate_json_schema(
        reply_schema, "reply_schema", require_closed=require_closed
    )

    return {
        "from_tenant_id": src,
        "to_tenant_id": dst,
        "direction": dir_norm,
        "allowed_caller_agents": callers,
        "allowed_target_agents": targets,
        "allowed_skills": skills,
        "data_classification": cls_norm,
        "input_schema": checked_input_schema,
        "reply_schema": checked_reply_schema,
        "allow_input_required": bool(allow_input_required),
        "required_attestations": attestations,
        "max_rpm": max_rpm,
    }


def validate_topology(
    cur: Any,
    from_tenant_id: str,
    to_tenant_id: str,
    direction: str,
) -> set[str]:
    """Verify *direction* matches the real ``crm_tenants`` ancestry and return root set."""
    if from_tenant_id == to_tenant_id:
        raise HandoffGrantError("self-grant is not permitted")
    if direction not in VALID_DIRECTIONS:
        raise HandoffGrantError(f"invalid direction {direction!r}")

    from_anc = tenant_ancestry(cur, from_tenant_id)
    if not from_anc:
        raise HandoffGrantError(f"unknown source tenant: {from_tenant_id!r}")
    to_anc = tenant_ancestry(cur, to_tenant_id)
    if not to_anc:
        raise HandoffGrantError(f"unknown target tenant: {to_tenant_id!r}")

    if direction == "parent_to_child":
        if from_tenant_id not in to_anc[1:]:
            raise HandoffGrantError(
                f"direction 'parent_to_child' requires {from_tenant_id!r} to be an ancestor "
                f"of {to_tenant_id!r}"
            )
    elif direction == "child_to_parent":
        if to_tenant_id not in from_anc[1:]:
            raise HandoffGrantError(
                f"direction 'child_to_parent' requires {to_tenant_id!r} to be an ancestor "
                f"of {from_tenant_id!r}"
            )
    elif direction == "sibling":
        from_parent = from_anc[1] if len(from_anc) >= 2 else None
        to_parent = to_anc[1] if len(to_anc) >= 2 else None
        if (
            not from_parent
            or not to_parent
            or from_parent != to_parent
            or from_tenant_id in to_anc[1:]
            or to_tenant_id in from_anc[1:]
        ):
            raise HandoffGrantError(
                f"direction 'sibling' requires {from_tenant_id!r} and {to_tenant_id!r} to share "
                "the same non-null parent_tenant_id"
            )

    return {from_anc[-1], to_anc[-1]}


def _tenant_is_phi_cur(cur: Any, tenant_id: str) -> bool:
    """Read ``crm_tenants.settings`` on *cur* and fail closed (True) if unreadable."""
    try:
        cur.execute("SELECT settings FROM crm_tenants WHERE id = %s", (tenant_id,))
        row = cur.fetchone()
    except Exception:
        return True
    if not isinstance(row, dict):
        return True
    raw_settings = row.get("settings")
    if isinstance(raw_settings, str):
        try:
            raw_settings = json.loads(raw_settings)
        except ValueError:
            return True
    if not isinstance(raw_settings, dict):
        return False
    return bool(
        raw_settings.get("contains_phi") is True
        or str(raw_settings.get("data_classification") or "").strip().lower() == "phi"
    )


def _check_root_authority(command: str, roots: set[str], expected_root: str | None) -> None:
    if expected_root is not None:
        if roots != {expected_root}:
            raise HandoffGrantError(
                f"tenants must sit under root tenant {expected_root!r} (got {sorted(roots)})"
            )
        return
    refusal = root_shell_refusal(command, roots)
    if refusal is not None:
        raise HandoffGrantError(refusal)


def _parse_schema_col(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    return dict(raw) if isinstance(raw, dict) else None


def _row_to_grant(row: dict[str, Any]) -> HandoffGrant:
    return HandoffGrant(
        id=str(row["id"]),
        from_tenant_id=str(row["from_tenant_id"]),
        to_tenant_id=str(row["to_tenant_id"]),
        direction=str(row["direction"]),
        allowed_caller_agents=tuple(row.get("allowed_caller_agents") or ()),
        allowed_target_agents=tuple(row.get("allowed_target_agents") or ()),
        allowed_skills=tuple(row.get("allowed_skills") or ()),
        data_classification=str(row.get("data_classification") or "non_phi"),
        input_schema=_parse_schema_col(row.get("input_schema")),
        reply_schema=_parse_schema_col(row.get("reply_schema")),
        allow_input_required=bool(row.get("allow_input_required", False)),
        required_attestations=tuple(row.get("required_attestations") or ()),
        allow_unattended=bool(row.get("allow_unattended", False)),
        max_rpm=int(row.get("max_rpm") or 30),
        active=bool(row.get("active", True)),
        created_by=row.get("created_by"),
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
    )


def upsert_handoff_grant(
    *,
    from_tenant_id: str,
    to_tenant_id: str,
    direction: str,
    allowed_caller_agents: Iterable[str],
    allowed_target_agents: Iterable[str],
    allowed_skills: Iterable[str] = (),
    data_classification: str = "non_phi",
    input_schema: dict[str, Any] | None = None,
    reply_schema: dict[str, Any] | None = None,
    allow_input_required: bool = False,
    required_attestations: Iterable[str] = (),
    allow_unattended: bool = False,
    max_rpm: int = 30,
    created_by: str | None = None,
    expected_root: str | None = None,
) -> HandoffGrant:
    """Create or update an active cross-tenant handoff grant (root-governed)."""
    spec = validate_grant_spec(
        from_tenant_id=from_tenant_id,
        to_tenant_id=to_tenant_id,
        direction=direction,
        allowed_caller_agents=allowed_caller_agents,
        allowed_target_agents=allowed_target_agents,
        allowed_skills=allowed_skills,
        data_classification=data_classification,
        input_schema=input_schema,
        reply_schema=reply_schema,
        allow_input_required=allow_input_required,
        required_attestations=required_attestations,
        max_rpm=max_rpm,
    )

    with (
        get_connection() as conn,
        conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur,
    ):
        roots = validate_topology(
            cur, spec["from_tenant_id"], spec["to_tenant_id"], spec["direction"]
        )
        _check_root_authority("genus tenant grant-handoff", roots, expected_root)

        if spec["data_classification"] == "phi":
            src_phi = _tenant_is_phi_cur(cur, spec["from_tenant_id"])
            dst_phi = _tenant_is_phi_cur(cur, spec["to_tenant_id"])
            if (src_phi or dst_phi) and "baa" not in spec["required_attestations"]:
                raise HandoffGrantError(
                    "phi grants touching a regulated tenant require 'baa' in required_attestations"
                )

        cur.execute(
            """INSERT INTO tenant_handoff_grants (
                   from_tenant_id, to_tenant_id, direction,
                   allowed_caller_agents, allowed_target_agents, allowed_skills,
                   data_classification, input_schema, reply_schema, allow_input_required,
                   required_attestations, allow_unattended,
                   max_rpm, active, created_by
               )
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s, TRUE, %s)
               ON CONFLICT (from_tenant_id, to_tenant_id, direction) DO UPDATE SET
                   allowed_caller_agents = EXCLUDED.allowed_caller_agents,
                   allowed_target_agents = EXCLUDED.allowed_target_agents,
                   allowed_skills = EXCLUDED.allowed_skills,
                   data_classification = EXCLUDED.data_classification,
                   input_schema = EXCLUDED.input_schema,
                   reply_schema = EXCLUDED.reply_schema,
                   allow_input_required = EXCLUDED.allow_input_required,
                   required_attestations = EXCLUDED.required_attestations,
                   allow_unattended = EXCLUDED.allow_unattended,
                   max_rpm = EXCLUDED.max_rpm,
                   active = TRUE,
                   created_by = COALESCE(EXCLUDED.created_by, tenant_handoff_grants.created_by),
                   updated_at = now()
               RETURNING *""",
            (
                spec["from_tenant_id"],
                spec["to_tenant_id"],
                spec["direction"],
                list(spec["allowed_caller_agents"]),
                list(spec["allowed_target_agents"]),
                list(spec["allowed_skills"]),
                spec["data_classification"],
                json.dumps(spec["input_schema"]) if spec["input_schema"] is not None else None,
                json.dumps(spec["reply_schema"]) if spec["reply_schema"] is not None else None,
                spec["allow_input_required"],
                list(spec["required_attestations"]),
                bool(allow_unattended),
                spec["max_rpm"],
                created_by,
            ),
        )
        row = dict(cur.fetchone())
        conn.commit()
        return _row_to_grant(row)


def list_handoff_grants(
    *,
    from_tenant_id: str | None = None,
    to_tenant_id: str | None = None,
    direction: str | None = None,
    active_only: bool = True,
) -> list[HandoffGrant]:
    """List cross-tenant handoff grants matching optional filters."""
    clauses: list[str] = []
    params: list[Any] = []
    if active_only:
        clauses.append("active = TRUE")
    if from_tenant_id:
        clauses.append("from_tenant_id = %s")
        params.append(from_tenant_id)
    if to_tenant_id:
        clauses.append("to_tenant_id = %s")
        params.append(to_tenant_id)
    if direction:
        clauses.append("direction = %s")
        params.append(direction)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        f"SELECT * FROM tenant_handoff_grants {where} "  # noqa: S608
        "ORDER BY from_tenant_id ASC, to_tenant_id ASC, direction ASC"
    )
    with (
        get_connection() as conn,
        conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur,
    ):
        cur.execute(sql, tuple(params))
        return [_row_to_grant(dict(r)) for r in cur.fetchall()]


def revoke_handoff_grant(
    *,
    from_tenant_id: str,
    to_tenant_id: str,
    direction: str,
    actor: str | None = None,
    expected_root: str | None = None,
) -> bool:
    """Deactivate a cross-tenant handoff grant (root-governed). Returns True if revoked."""
    src = str(from_tenant_id or "").strip()
    dst = str(to_tenant_id or "").strip()
    dir_norm = str(direction or "").strip()
    if not src or not dst or dir_norm not in VALID_DIRECTIONS:
        raise HandoffGrantError("from_tenant_id, to_tenant_id, and a valid direction are required")

    with (
        get_connection() as conn,
        conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur,
    ):
        from_anc = tenant_ancestry(cur, src)
        to_anc = tenant_ancestry(cur, dst)
        roots = {a[-1] for a in (from_anc, to_anc) if a}
        if roots:
            _check_root_authority("genus tenant revoke-handoff", roots, expected_root)

        cur.execute(
            """UPDATE tenant_handoff_grants
                  SET active = FALSE, updated_at = now()
                WHERE from_tenant_id = %s
                  AND to_tenant_id = %s
                  AND direction = %s
                  AND active = TRUE""",
            (src, dst, dir_norm),
        )
        revoked = bool(cur.rowcount)
        conn.commit()
        return revoked


def get_active_grant(
    from_tenant_id: str,
    to_tenant_id: str,
    *,
    direction: str | None = None,
) -> HandoffGrant | None:
    """Return the active grant from *from_tenant_id* to *to_tenant_id*, or None."""
    clauses = ["from_tenant_id = %s", "to_tenant_id = %s", "active = TRUE"]
    params: list[Any] = [from_tenant_id, to_tenant_id]
    if direction:
        clauses.append("direction = %s")
        params.append(direction)

    sql = (
        f"SELECT * FROM tenant_handoff_grants WHERE {' AND '.join(clauses)} "  # noqa: S608
        "ORDER BY updated_at DESC LIMIT 1"
    )
    with (
        get_connection() as conn,
        conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur,
    ):
        cur.execute(sql, tuple(params))
        row = cur.fetchone()
        return _row_to_grant(dict(row)) if row is not None else None


def _tenant_child_data_access(tenant_id: str) -> bool:
    from robothor.crm.dal import tenant_child_data_access

    return bool(tenant_child_data_access(tenant_id))


def evaluate_handoff(
    *,
    from_tenant: str,
    to_tenant: str,
    caller_agent: str,
    target_agent: str,
    skill_id: str | None = None,
    presented_attestations: Collection[str] = (),
    attended: bool = False,
    direction: str | None = None,
    grant: HandoffGrant | None = None,
    check_rate_limit: bool = True,
    message_classification: str | None = None,
    source_tenant_phi: bool = False,
    target_tenant_phi: bool = False,
    has_free_text: bool = False,
    has_structured_data: bool = False,
    has_non_data_parts: bool = False,
    data_payloads: Collection[Any] = (),
    is_reply: bool = False,
    check_skill: bool = True,
    child_data_access_checker: Callable[[str], bool] | None = None,
) -> HandoffDecision:
    """Evaluate whether a cross-tenant A2A handoff is permitted.

    Deny by default: requires an active matching grant, explicit caller and
    target agent allowlist membership, optional skill membership, required
    attestations, data classification compliance, attendance/unattended policy
    (including ``crm_tenants.child_data_access`` for unattended
    ``parent_to_child``), and sliding-window RPM budget.
    """
    if not from_tenant or not to_tenant or from_tenant == to_tenant:
        return HandoffDecision(False, "invalid cross-tenant pair", None)

    resolved = (
        grant
        if grant is not None
        else get_active_grant(from_tenant, to_tenant, direction=direction)
    )
    if resolved is None or not resolved.active:
        return HandoffDecision(False, "no active handoff grant", None)
    if resolved.from_tenant_id != from_tenant or resolved.to_tenant_id != to_tenant:
        return HandoffDecision(False, "grant tenant pair mismatch", None)

    if caller_agent not in resolved.allowed_caller_agents:
        return HandoffDecision(
            False,
            f"caller agent '{caller_agent}' is not in grant allowed_caller_agents",
            resolved,
        )

    if target_agent not in resolved.allowed_target_agents:
        return HandoffDecision(
            False,
            f"target agent '{target_agent}' is not in grant allowed_target_agents",
            resolved,
        )

    if check_skill:
        if resolved.allowed_skills:
            if not skill_id or skill_id not in resolved.allowed_skills:
                return HandoffDecision(
                    False,
                    f"skill '{skill_id or ''}' is not in grant allowed_skills",
                    resolved,
                )
        elif resolved.data_classification == "non_phi" and skill_id:
            return HandoffDecision(
                False,
                "non_phi_skill_not_allowlisted: non_phi grants with empty allowed_skills "
                "reject arbitrary skillId values",
                resolved,
            )

    if resolved.data_classification not in VALID_CLASSIFICATIONS:
        return HandoffDecision(
            False,
            f"unsupported grant data_classification '{resolved.data_classification}'",
            resolved,
        )

    if is_reply and not resolved.allow_input_required:
        prefix = (
            "non_phi_replies_disabled"
            if resolved.data_classification == "non_phi"
            else "replies_disabled"
        )
        return HandoffDecision(
            False,
            f"{prefix}: grant does not enable allow_input_required for multi-turn replies",
            resolved,
        )

    if (
        resolved.data_classification == "phi"
        and (source_tenant_phi or target_tenant_phi)
        and "baa" not in resolved.required_attestations
    ):
        return HandoffDecision(
            False,
            "phi_grant_requires_baa_attestation: phi grants touching a regulated tenant "
            "require 'baa' in required_attestations",
            resolved,
        )

    missing_att = set(resolved.required_attestations) - set(presented_attestations)
    if missing_att:
        return HandoffDecision(
            False,
            f"missing required attestations: {', '.join(sorted(missing_att))}",
            resolved,
        )

    # Data classification enforcement
    msg_cls = message_classification.strip().lower() if message_classification else None
    if resolved.data_classification == "non_phi":
        if msg_cls == "phi":
            return HandoffDecision(
                False,
                "message data classification 'phi' is denied by 'non_phi' grant",
                resolved,
            )
        if has_free_text or has_non_data_parts or not has_structured_data:
            return HandoffDecision(
                False,
                "non_phi_structured_data_only: non_phi grants accept only structured data "
                "parts (no text, url, or raw parts)",
                resolved,
            )
        if source_tenant_phi and msg_cls != "non_phi":
            return HandoffDecision(
                False,
                "undeclared message classification from regulated tenant denied by 'non_phi' grant",
                resolved,
            )
        if not is_reply and resolved.input_schema is None:
            return HandoffDecision(
                False,
                "non_phi_schema_required: non_phi grants require a pinned input_schema",
                resolved,
            )
        if is_reply and resolved.reply_schema is None:
            return HandoffDecision(
                False,
                "non_phi_replies_disabled: non_phi grants require a closed reply_schema "
                "for replies",
                resolved,
            )

    # Pinned JSON Schema enforcement applies to ALL grant classifications (non_phi, standard, phi).
    pinned_schema = resolved.reply_schema if is_reply else resolved.input_schema
    if pinned_schema is not None:
        err_prefix = (
            "non_phi_schema_violation"
            if resolved.data_classification == "non_phi"
            else "schema_violation"
        )
        if not data_payloads:
            return HandoffDecision(
                False,
                f"{err_prefix}: pinned schema requires at least one structured data part",
                resolved,
            )
        validator = jsonschema.Draft202012Validator(
            pinned_schema,
            format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER,
        )
        for payload in data_payloads:
            try:
                validator.validate(payload)
            except jsonschema.ValidationError as exc:
                return HandoffDecision(
                    False,
                    f"{err_prefix}: {_format_schema_violation(exc)}",
                    resolved,
                )

    # Attendance / unattended policy
    if not attended:
        if not resolved.allow_unattended:
            return HandoffDecision(False, "unattended handoff is not permitted by grant", resolved)
        if resolved.direction == "parent_to_child":
            checker = child_data_access_checker or _tenant_child_data_access
            if not checker(from_tenant):
                return HandoffDecision(
                    False,
                    "unattended parent_to_child handoff requires crm_tenants.child_data_access = TRUE",
                    resolved,
                )

    if check_rate_limit and not _consume_rpm_slot(resolved.id, resolved.max_rpm):
        return HandoffDecision(False, "grant rate limit exceeded", resolved)

    return HandoffDecision(True, "allowed", resolved)
