"""Bridge A2A v1.0 router — local task inspection, cross-cell routing, callbacks, and grant CRUD.

Local inspection routes (Phase 1):
  - ``GET /api/a2a/v1/tasks`` — tenant-admin read-only task list
  - ``GET /api/a2a/v1/tasks/{task_id}`` — tenant-admin read (or cross-cell engine proxy when ``target_tenant`` differs)

Cross-cell engine routes (Phase 2 — service token with ``a2a:bridge`` + active grant):
  - ``GET /api/a2a/v1/agents`` — discover org/federated AgentCards across granted target cells
  - ``POST /api/a2a/v1/message:send`` — evaluate grant/attestations/classification/hops/RPM and forward strict A2A v1.0 ``SendMessageRequest`` to target ``/a2a/v1/agents/{agent_id}/message:send``
  - ``POST /api/a2a/v1/tasks/{task_id}:reply`` — proxy reply to target cell
  - ``POST /api/a2a/v1/tasks/{task_id}:cancel`` — proxy cancel to target cell
  - ``POST /api/a2a/v1/callback`` — receive callee state updates, mirror into caller proxy row, publish Valkey event

Root-admin grant CRUD routes (``require_root_operator``):
  - ``GET /api/a2a/v1/grants``
  - ``POST /api/a2a/v1/grants``
  - ``DELETE /api/a2a/v1/grants``
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from typing import Any

from deps import get_tenant_id
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from robothor.a2a import grants as a2a_grants
from robothor.a2a import store as a2a_store
from robothor.a2a.grants import (
    CROSS_TENANT_VISIBILITIES,
    MAX_A2A_HOPS,
    SCOPE_A2A_BRIDGE,
    HandoffGrant,
    HandoffGrantError,
)
from robothor.a2a.models import (
    TERMINAL_STATES,
    Artifact,
    Message,
    SendMessageConfiguration,
    SendMessageRequest,
    Task,
    TaskState,
)
from robothor.a2a.store import InvalidStateTransitionError
from robothor.sanitize import sanitize_log
from routers import _engine_client
from routers._audit import audited
from routers._operator import require_root_operator, require_tenant_admin

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/a2a/v1", tags=["a2a"])

_MAX_LIMIT = 200
_DISCOVERY_TIMEOUT_S = 5.0
#: Engine ``/a2a/v1/*`` is in ``_CONTROL_PATHS`` and requires ``engine:control``.
_ENGINE_A2A_SCOPES = ("engine:control",)
_SAFE_AGENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _list_tasks(**kwargs: Any) -> list[Task]:
    return a2a_store.list_tasks(**kwargs)


def _get_task(task_id: str, tenant_id: str) -> Task | None:
    return a2a_store.get_task(task_id, tenant_id=tenant_id)


def _require_a2a_engine(request: Request) -> Any:
    auth = getattr(request.state, "auth", None)
    if auth is None or not auth.is_service or not auth.has_scope(SCOPE_A2A_BRIDGE):
        raise HTTPException(status_code=403, detail="a2a engine service token required")
    return auth


def _require_a2a_caller_agent(auth: Any) -> str:
    """Fail closed if a cross-tenant engine service token omits ``agent_id``."""
    caller_agent = str(getattr(auth, "agent_id", None) or "").strip()
    if not caller_agent:
        raise HTTPException(status_code=403, detail="caller agent identity is required")
    return caller_agent


def _parse_wait_seconds(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise HTTPException(status_code=422, detail="waitSeconds must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="waitSeconds must be an integer") from None
    if value < 0 or value > 120:
        raise HTTPException(status_code=422, detail="waitSeconds must be between 0 and 120")
    return value


def _classify_decision_denial(reason: str) -> tuple[int, str]:
    """Map an ``evaluate_handoff`` denial reason to ``(http_status, error_code)``."""
    if "rate limit" in reason.lower():
        return 429, "rate_limited"
    if reason.startswith("phi_grant_requires_baa_attestation"):
        return 403, "phi_grant_requires_baa_attestation"
    if reason.startswith("replies_disabled"):
        return 403, "replies_disabled"
    for prefix in (
        "non_phi_structured_data_only",
        "non_phi_schema_required",
        "non_phi_schema_violation",
        "non_phi_replies_disabled",
        "non_phi_skill_not_allowlisted",
        "schema_violation",
    ):
        if reason.startswith(prefix):
            return 422, prefix
    return 403, "handoff_denied"


_NON_PHI_REDACTED_STATUS = "non_phi_response_redacted"


def _redact_parts(parts: Any) -> tuple[list[dict[str, Any]], bool]:
    """Keep only structured ``data`` parts; strip any ``text``, ``url``, or ``raw`` fields."""
    if not isinstance(parts, list):
        return [], False
    clean: list[dict[str, Any]] = []
    redacted = False
    for part in parts:
        if not isinstance(part, dict):
            redacted = True
            continue
        if part.get("data") is None:
            redacted = True
            continue
        if (
            part.get("text") is not None
            or part.get("url") is not None
            or part.get("raw") is not None
        ):
            clean.append({k: v for k, v in part.items() if k not in {"text", "url", "raw"}})
            redacted = True
        else:
            clean.append(dict(part))
    return clean, redacted


def _redact_status_message(status_msg: Any) -> tuple[Any, bool]:
    """Replace non-empty free-text status messages with ``_NON_PHI_REDACTED_STATUS``."""
    if status_msg is None:
        return None, False
    if isinstance(status_msg, str):
        if status_msg.strip() and status_msg != _NON_PHI_REDACTED_STATUS:
            return _NON_PHI_REDACTED_STATUS, True
        return status_msg, False
    if isinstance(status_msg, dict):
        parts = status_msg.get("parts")
        clean_parts, redacted = _redact_parts(parts)
        if not redacted:
            return dict(status_msg), False
        if clean_parts:
            return {**status_msg, "parts": clean_parts}, True
        return {**status_msg, "parts": [{"text": _NON_PHI_REDACTED_STATUS}]}, True
    return _NON_PHI_REDACTED_STATUS, True


def _redact_container_list(items: Any) -> tuple[list[dict[str, Any]], bool]:
    """Strip non-data parts from artifacts or history messages; drop items with no data left."""
    if not isinstance(items, list):
        return [], False
    cleaned: list[dict[str, Any]] = []
    redacted = False
    for item in items:
        if not isinstance(item, dict):
            redacted = True
            continue
        clean_parts, item_redacted = _redact_parts(item.get("parts"))
        if item_redacted:
            redacted = True
        if clean_parts:
            cleaned.append({**item, "parts": clean_parts})
        elif item.get("parts"):
            redacted = True
    return cleaned, redacted


def _redact_non_phi_task_response(payload: Any) -> tuple[Any, bool]:
    """Redact non-data fields from a regulated callee's Task / SendMessageResponse.

    Preserves task state, IDs, metadata, and structured ``data`` parts so callers
    always observe terminal transitions without any free-text leakage.
    """
    if not isinstance(payload, dict):
        return payload, False
    wrapped = isinstance(payload.get("task"), dict)
    raw_task = payload["task"] if wrapped else payload
    task = dict(raw_task)
    redacted = False

    status_obj = task.get("status")
    if isinstance(status_obj, dict) and status_obj.get("message") is not None:
        clean_sm, sm_redacted = _redact_status_message(status_obj.get("message"))
        if sm_redacted:
            redacted = True
            task["status"] = {**status_obj, "message": clean_sm}

    if "artifacts" in task:
        clean_arts, arts_redacted = _redact_container_list(task.get("artifacts"))
        if arts_redacted:
            redacted = True
        task["artifacts"] = clean_arts

    for field in ("history", "messages"):
        if field in task:
            clean_msgs, msgs_redacted = _redact_container_list(task.get(field))
            if msgs_redacted:
                redacted = True
            task[field] = clean_msgs

    if wrapped:
        return {**payload, "task": task}, redacted
    return task, redacted


def _redact_non_phi_callback_body(body: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Redact non-data fields from a regulated callee's callback while preserving state."""
    cleaned = dict(body)
    redacted = False

    if body.get("status_message") is not None:
        clean_sm, sm_redacted = _redact_status_message(body.get("status_message"))
        if sm_redacted:
            redacted = True
            cleaned["status_message"] = clean_sm

    if "artifacts" in body:
        clean_arts, arts_redacted = _redact_container_list(body.get("artifacts"))
        if arts_redacted:
            redacted = True
        cleaned["artifacts"] = clean_arts

    for field in ("history", "messages"):
        if field in body:
            clean_msgs, msgs_redacted = _redact_container_list(body.get(field))
            if msgs_redacted:
                redacted = True
            cleaned[field] = clean_msgs

    return cleaned, redacted


def _classify_message_parts(message: Message) -> tuple[bool, bool, bool]:
    has_free_text = any(p.text is not None for p in message.parts)
    has_non_data_parts = any(
        p.text is not None or p.url is not None or p.raw is not None or p.data is None
        for p in message.parts
    )
    has_structured_data = bool(message.parts) and all(
        p.data is not None and p.text is None and p.url is None and p.raw is None
        for p in message.parts
    )
    return has_free_text, has_non_data_parts, has_structured_data


def _correlation_id(request: Request, fallback: str | None = None) -> str:
    return (
        fallback
        or getattr(request.state, "correlation_id", None)
        or request.headers.get("x-correlation-id")
        or uuid.uuid4().hex
    )


def _attestations() -> list[str]:
    from robothor.auth.runtime import org_remote_attestations

    return sorted(org_remote_attestations())


def _tenant_is_phi(tenant_id: str) -> bool:
    """Return True if *tenant_id*'s settings flag it as holding PHI / regulated data.

    Fails closed (returns True) if the tenant row is missing/unreadable or the
    database lookup raises so an outage cannot downgrade a regulated tenant.
    """
    try:
        from robothor.crm.dal import get_tenant

        row = get_tenant(tenant_id)
        if not isinstance(row, dict):
            logger.warning(
                "A2A _tenant_is_phi: tenant %r not found or unreadable; failing closed as PHI",
                sanitize_log(tenant_id),
            )
            return True
        settings = row.get("settings")
        if not isinstance(settings, dict):
            return False
        return bool(
            settings.get("contains_phi") is True
            or str(settings.get("data_classification") or "").strip().lower() == "phi"
        )
    except Exception:
        logger.warning(
            "A2A _tenant_is_phi: DB lookup failed for %r; failing closed as PHI",
            sanitize_log(tenant_id),
            exc_info=True,
        )
        return True


def _parse_hop_headers(request: Request) -> tuple[int, list[str]]:
    raw_hop = (request.headers.get("x-a2a-hop-count") or "").strip()
    hop_count = 0
    if raw_hop:
        try:
            hop_count = int(raw_hop)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid X-A2A-Hop-Count") from None
        if hop_count < 0:
            raise HTTPException(status_code=400, detail="invalid X-A2A-Hop-Count")
    raw_chain = (request.headers.get("x-a2a-call-chain") or "").strip()
    call_chain = [item.strip() for item in raw_chain.split(",") if item.strip()]
    return hop_count, call_chain


def _check_uuid(task_id: str) -> str:
    try:
        uuid.UUID(task_id)
    except ValueError:
        raise HTTPException(
            status_code=404, detail="unknown task", headers={"Cache-Control": "no-store"}
        ) from None
    return task_id


def _is_valid_uuid_str(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except (ValueError, AttributeError):
        return False


def _extract_task_id(answer: Any) -> str:
    """Extract task ID from ``SendMessageResponse`` (``{"task": {"id": ...}}``) or bare Task."""
    if not isinstance(answer, dict):
        return ""
    inner = answer.get("task")
    if isinstance(inner, dict):
        return str(inner.get("id") or "")
    return str(answer.get("id") or "")


# ── Phase 1 + Cross-Cell Task Inspection ────────────────────────────────────


@router.get("/tasks")
def list_a2a_tasks(
    request: Request,
    agent_id: str | None = None,
    state: str | None = None,
    context_id: str | None = None,
    correlation_id: str | None = None,
    direction: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    require_tenant_admin(request)
    tasks = _list_tasks(
        tenant_id=get_tenant_id(request),
        agent_id=agent_id,
        state=state,
        context_id=context_id,
        correlation_id=correlation_id,
        direction=direction,
        limit=max(1, min(limit, _MAX_LIMIT)),
        offset=max(0, offset),
    )
    return {"tasks": [t.to_wire_dict() for t in tasks]}


@router.get("/tasks/{task_id}")
async def get_a2a_task(
    task_id: str,
    request: Request,
    response: Response,
    target_tenant: str | None = None,
) -> Any:
    response.headers["Cache-Control"] = "no-store"
    _check_uuid(task_id)

    auth = getattr(request.state, "auth", None)
    caller_tenant = getattr(auth, "tenant_id", None) or get_tenant_id(request)
    if target_tenant and target_tenant != caller_tenant:
        auth = _require_a2a_engine(request)
        caller_agent = _require_a2a_caller_agent(auth)
        grant = await asyncio.to_thread(a2a_grants.get_active_grant, auth.tenant_id, target_tenant)
        if grant is None:
            raise HTTPException(status_code=403, detail="no active handoff grant for target tenant")
        if caller_agent not in grant.allowed_caller_agents:
            raise HTTPException(status_code=403, detail="caller agent not permitted by grant")
        corr = _correlation_id(request)
        status, body = await _engine_client.engine_request(
            "GET",
            f"/a2a/v1/tasks/{task_id}",
            extra_headers={
                "X-Correlation-Id": corr,
                "X-A2A-Caller-Tenant": auth.tenant_id,
                "X-A2A-Caller-Agent": caller_agent,
            },
            scopes=_ENGINE_A2A_SCOPES,
            tenant=target_tenant,
        )
        if status == 200 and grant.data_classification == "non_phi":
            target_phi = await asyncio.to_thread(_tenant_is_phi, target_tenant)
            if target_phi:
                body, redacted = _redact_non_phi_task_response(body)
                if redacted:
                    logger.warning(
                        "Redacted non-data callee response fields on GET task %s (%s -> %s)",
                        sanitize_log(task_id),
                        sanitize_log(auth.tenant_id),
                        sanitize_log(target_tenant),
                    )
                    audited(
                        request,
                        "a2a.bridge.task_read",
                        action=f"{auth.tenant_id}->{target_tenant}:{task_id}",
                        status="ok",
                        grant_id=grant.id,
                        task_id=task_id,
                        correlation_id=corr,
                        response_redacted=True,
                    )
        return JSONResponse(status_code=status, content=body, headers={"Cache-Control": "no-store"})

    require_tenant_admin(request)
    task = await asyncio.to_thread(_get_task, task_id, get_tenant_id(request))
    if task is None:
        raise HTTPException(
            status_code=404, detail="unknown task", headers={"Cache-Control": "no-store"}
        )
    return task.to_wire_dict()


# ── Cross-Cell Discovery ────────────────────────────────────────────────────


async def _fetch_target_cards(
    grant: HandoffGrant,
    *,
    correlation_id: str,
    tag: str | None,
) -> list[dict[str, Any]]:
    try:
        status, body = await asyncio.wait_for(
            _engine_client.engine_request(
                "GET",
                "/a2a/v1/agents",
                extra_headers={"X-Correlation-Id": correlation_id},
                scopes=_ENGINE_A2A_SCOPES,
                timeout=_DISCOVERY_TIMEOUT_S,
                tenant=grant.to_tenant_id,
            ),
            timeout=_DISCOVERY_TIMEOUT_S + 1.0,
        )
    except (TimeoutError, ValueError):
        return []

    if status != 200 or not isinstance(body, dict):
        return []

    raw_agents = body.get("agents") or []
    allowed_targets = set(grant.allowed_target_agents)
    wanted_tag = tag.strip().lower() if tag else None
    matched: list[dict[str, Any]] = []

    for card in raw_agents:
        if not isinstance(card, dict):
            continue
        vis = str(card.get("visibility") or "").strip().lower()
        if vis and vis not in CROSS_TENANT_VISIBILITIES:
            continue
        agent_id = str(card.get("agentId") or card.get("agent_id") or "").strip()
        if not agent_id:
            skills = card.get("skills") or []
            if skills and isinstance(skills[0], dict):
                agent_id = str(skills[0].get("id") or "").strip()
        if not agent_id or agent_id not in allowed_targets:
            continue
        if wanted_tag:
            skills = card.get("skills") or []
            tags = {
                str(t).lower() for s in skills if isinstance(s, dict) for t in (s.get("tags") or [])
            }
            if wanted_tag not in tags:
                continue
        matched.append(
            {
                "agent_id": agent_id,
                "tenant": grant.to_tenant_id,
                "direction": grant.direction,
                "visibility": vis or "org",
                "card": card,
            }
        )
    return matched


@router.get("/agents")
async def discover_cross_tenant_agents(
    request: Request,
    tenant: str | None = None,
    tag: str | None = None,
) -> dict[str, Any]:
    """Return cross-tenant AgentCards authorized by active outgoing handoff grants."""
    auth = _require_a2a_engine(request)
    caller_agent = auth.agent_id or auth.actor_id
    corr = _correlation_id(request)

    active_grants = await asyncio.to_thread(
        a2a_grants.list_handoff_grants,
        from_tenant_id=auth.tenant_id,
        to_tenant_id=tenant or None,
        active_only=True,
    )
    applicable = [
        g for g in active_grants if not caller_agent or caller_agent in g.allowed_caller_agents
    ]
    if not applicable:
        return {"agents": []}

    batches = await asyncio.gather(
        *(_fetch_target_cards(g, correlation_id=corr, tag=tag) for g in applicable)
    )
    agents: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for batch in batches:
        for entry in batch:
            key = (entry["tenant"], entry["agent_id"])
            if key not in seen:
                seen.add(key)
                agents.append(entry)
    agents.sort(key=lambda item: (item["tenant"], item["agent_id"]))
    return {"agents": agents}


# ── Cross-Cell Message Routing, Reply, Cancel ───────────────────────────────


@router.post("/message:send")
async def route_cross_tenant_message(request: Request) -> JSONResponse:
    """Evaluate handoff grant policy and forward strict A2A v1.0 SendMessageRequest to target cell."""
    auth = _require_a2a_engine(request)
    try:
        raw_body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid JSON body") from None
    if not isinstance(raw_body, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")

    raw_meta = raw_body.get("metadata")
    req_meta: dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, dict) else {}

    target_tenant = str(
        raw_body.get("tenant")
        or raw_body.get("targetTenant")
        or raw_body.get("target_tenant")
        or req_meta.get("targetTenant")
        or req_meta.get("target_tenant")
        or ""
    ).strip()
    if not target_tenant:
        raise HTTPException(status_code=422, detail="target tenant is required")

    target_agent = str(
        raw_body.get("target")
        or raw_body.get("agentId")
        or raw_body.get("agent_id")
        or req_meta.get("targetAgent")
        or req_meta.get("target_agent")
        or ""
    ).strip()
    if not target_agent or not _SAFE_AGENT_ID.fullmatch(target_agent):
        raise HTTPException(status_code=422, detail="valid target agent id is required")

    # Validate strict A2A v1.0 Message + SendMessageConfiguration
    raw_cfg = raw_body.get("configuration")
    cfg_dict: dict[str, Any] = dict(raw_cfg) if isinstance(raw_cfg, dict) else {}
    wait_seconds_raw = req_meta.get("waitSeconds")
    if "waitSeconds" in cfg_dict:
        wait_seconds_raw = cfg_dict.pop("waitSeconds")
        parsed_cfg_wait = _parse_wait_seconds(wait_seconds_raw)
        cfg_dict.setdefault("returnImmediately", (parsed_cfg_wait or 0) == 0)
    parsed_wait = _parse_wait_seconds(wait_seconds_raw)
    try:
        message = Message.model_validate(raw_body.get("message"))
        configuration = SendMessageConfiguration.model_validate(cfg_dict)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    caller_tenant = auth.tenant_id
    caller_agent = _require_a2a_caller_agent(auth)
    corr = _correlation_id(
        request,
        fallback=str(raw_body.get("correlationId") or req_meta.get("correlationId") or "") or None,
    )
    skill_id = str(raw_body.get("skillId") or req_meta.get("skillId") or "").strip() or None
    idempotency_key = (
        str(raw_body.get("idempotencyKey") or req_meta.get("idempotencyKey") or "").strip() or None
    )
    attended = bool(raw_body.get("attended", False))
    caller_task_id = str(
        raw_body.get("callerTaskId")
        or raw_body.get("caller_task_id")
        or req_meta.get("callerTaskId")
        or ""
    ).strip()

    # Hop limit & loop prevention before touching target engine
    hop_count, call_chain = _parse_hop_headers(request)
    if hop_count >= MAX_A2A_HOPS:
        audited(
            request,
            "a2a.bridge.route",
            action=f"{caller_tenant}->{target_tenant}:{target_agent}",
            status="denied",
            correlation_id=corr,
            reason="hop_limit_exceeded",
        )
        return JSONResponse(
            status_code=409,
            content={"error": "hop_limit_exceeded", "message": "A2A hop limit exceeded"},
        )
    target_hop = f"{target_tenant}:{target_agent}"
    if target_hop in call_chain:
        audited(
            request,
            "a2a.bridge.route",
            action=f"{caller_tenant}->{target_tenant}:{target_agent}",
            status="denied",
            correlation_id=corr,
            reason="loop_detected",
        )
        return JSONResponse(
            status_code=409,
            content={"error": "loop_detected", "message": "A2A call loop detected"},
        )

    # System-level part validation & data classification extraction
    msg_meta = message.metadata or {}
    msg_classification = (
        request.headers.get("x-a2a-data-classification")
        or req_meta.get("dataClassification")
        or req_meta.get("data_classification")
        or msg_meta.get("dataClassification")
        or msg_meta.get("data_classification")
    )
    has_free_text, has_non_data_parts, has_structured_data = _classify_message_parts(message)
    attestations = _attestations()
    source_phi = await asyncio.to_thread(_tenant_is_phi, caller_tenant)
    target_phi = await asyncio.to_thread(_tenant_is_phi, target_tenant)

    decision = await asyncio.to_thread(
        a2a_grants.evaluate_handoff,
        from_tenant=caller_tenant,
        to_tenant=target_tenant,
        caller_agent=caller_agent,
        target_agent=target_agent,
        skill_id=skill_id,
        presented_attestations=attestations,
        attended=attended,
        message_classification=str(msg_classification) if msg_classification is not None else None,
        source_tenant_phi=source_phi,
        target_tenant_phi=target_phi,
        has_free_text=has_free_text,
        has_structured_data=has_structured_data,
        has_non_data_parts=has_non_data_parts,
        data_payloads=[p.data for p in message.parts if p.data is not None],
        is_reply=False,
    )
    if not decision.allowed or decision.grant is None:
        status_code, err_code = _classify_decision_denial(decision.reason)
        audited(
            request,
            "a2a.bridge.route",
            action=f"{caller_tenant}->{target_tenant}:{target_agent}",
            status="denied",
            grant_id=decision.grant.id if decision.grant else None,
            correlation_id=corr,
            reason=decision.reason,
        )
        return JSONResponse(
            status_code=status_code,
            content={"error": err_code, "message": decision.reason},
        )

    grant = decision.grant
    if (
        grant.data_classification == "non_phi"
        and message.context_id
        and not _is_valid_uuid_str(message.context_id)
    ):
        audited(
            request,
            "a2a.bridge.route",
            action=f"{caller_tenant}->{target_tenant}:{target_agent}",
            status="denied",
            grant_id=grant.id,
            correlation_id=corr,
            reason="non_phi_invalid_context_id",
        )
        return JSONResponse(
            status_code=422,
            content={
                "error": "non_phi_invalid_context_id",
                "message": "non_phi grants require contextId to be a valid UUID",
            },
        )

    if grant.data_classification == "non_phi" and any(
        not _is_valid_uuid_str(str(tid)) for tid in (message.reference_task_ids or [])
    ):
        audited(
            request,
            "a2a.bridge.route",
            action=f"{caller_tenant}->{target_tenant}:{target_agent}",
            status="denied",
            grant_id=grant.id,
            correlation_id=corr,
            reason="non_phi_invalid_reference_task_ids",
        )
        return JSONResponse(
            status_code=422,
            content={
                "error": "non_phi_invalid_reference_task_ids",
                "message": "non_phi grants require referenceTaskIds entries to be valid UUIDs",
            },
        )

    caller_hop = f"{caller_tenant}:{caller_agent}"
    forwarded_chain = list(call_chain)
    if not forwarded_chain or forwarded_chain[-1] != caller_hop:
        forwarded_chain.append(caller_hop)

    forward_headers: dict[str, str] = {
        "X-Correlation-Id": corr,
        "X-A2A-Caller-Tenant": caller_tenant,
        "X-A2A-Caller-Agent": caller_agent,
        "X-A2A-Grant-Id": grant.id,
        "X-A2A-Attestations": ",".join(attestations),
        # Forward hop_count without incrementing; target cell's dispatcher performs the
        # single +1 increment so multi-hop chains count 1, 2, 3 without double-counting.
        "X-A2A-Hop-Count": str(hop_count),
        "X-A2A-Call-Chain": ",".join(forwarded_chain),
    }
    traceparent = request.headers.get("x-traceparent") or request.headers.get("traceparent")
    if traceparent:
        forward_headers["X-Traceparent"] = traceparent

    if grant.data_classification == "non_phi":
        # Allowlist-only metadata forwarding: never pass arbitrary caller-supplied
        # free-text metadata keys across a non_phi boundary.
        forward_meta: dict[str, Any] = {}
        if msg_classification:
            forward_meta["dataClassification"] = str(msg_classification)
        crm_tid = str(req_meta.get("crmTaskId") or "").strip()
        if crm_tid and _is_valid_uuid_str(crm_tid):
            forward_meta["crmTaskId"] = crm_tid
        safe_msg_meta = (
            {"dataClassification": str(msg_classification)} if msg_classification else None
        )
        forwarded_message = message.model_copy(update={"metadata": safe_msg_meta})
    else:
        forward_meta = {
            k: v for k, v in req_meta.items() if k not in {"pushCallbackUrl", "push_callback_url"}
        }
        forwarded_message = message

    forward_meta["correlationId"] = corr
    if idempotency_key:
        forward_meta["idempotencyKey"] = (
            hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:32]
            if grant.data_classification == "non_phi"
            else idempotency_key
        )
    if skill_id:
        forward_meta["skillId"] = skill_id
    if caller_task_id:
        forward_meta["callerTaskId"] = caller_task_id
    if parsed_wait is not None:
        forward_meta["waitSeconds"] = parsed_wait

    strict_request = SendMessageRequest(
        tenant=target_tenant,
        message=forwarded_message,
        configuration=configuration,
        metadata=forward_meta,
    )
    wait_s = (
        0 if configuration.return_immediately else (parsed_wait if parsed_wait is not None else 60)
    )
    timeout = max(30.0, float(wait_s) + 15.0)
    try:
        status, answer = await _engine_client.engine_request(
            "POST",
            f"/a2a/v1/agents/{target_agent}/message:send",
            json=strict_request.to_wire_dict(),
            extra_headers=forward_headers,
            scopes=_ENGINE_A2A_SCOPES,
            timeout=timeout,
            tenant=target_tenant,
        )
    except ValueError:
        audited(
            request,
            "a2a.bridge.route",
            action=f"{caller_tenant}->{target_tenant}:{target_agent}",
            status="error",
            grant_id=grant.id,
            correlation_id=corr,
            reason="no_engine_url",
        )
        return JSONResponse(
            status_code=503,
            content={"error": "engine_unavailable", "message": "target engine URL unavailable"},
        )

    task_id = _extract_task_id(answer)
    response_redacted = False
    if status == 200 and grant.data_classification == "non_phi" and target_phi:
        answer, response_redacted = _redact_non_phi_task_response(answer)
        if response_redacted:
            logger.warning(
                "Redacted non-data callee response fields on message:send task %s (%s -> %s)",
                sanitize_log(task_id),
                sanitize_log(caller_tenant),
                sanitize_log(target_tenant),
            )

    audited(
        request,
        "a2a.bridge.route",
        action=f"{caller_tenant}->{target_tenant}:{target_agent}",
        status="ok" if status == 200 else "error",
        grant_id=grant.id,
        task_id=task_id or None,
        correlation_id=corr,
        from_tenant_id=caller_tenant,
        to_tenant_id=target_tenant,
        http_status=status,
        response_redacted=True if response_redacted else None,
    )
    return JSONResponse(status_code=status, content=answer)


@router.post("/tasks/{task_id}:reply")
async def proxy_cross_tenant_reply(task_id: str, request: Request) -> JSONResponse:
    """Evaluate handoff policy on the reply message and proxy to the target cell engine."""
    auth = _require_a2a_engine(request)
    caller_agent = _require_a2a_caller_agent(auth)
    _check_uuid(task_id)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid JSON body") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")

    target_tenant = str(
        request.query_params.get("target_tenant")
        or body.get("targetTenant")
        or body.get("target_tenant")
        or ""
    ).strip()
    if not target_tenant or target_tenant == auth.tenant_id:
        raise HTTPException(status_code=422, detail="cross-tenant targetTenant is required")

    try:
        reply_message = Message.model_validate(body.get("message"))
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    raw_meta = body.get("metadata")
    reply_meta: dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    msg_meta = reply_message.metadata or {}
    msg_classification = (
        request.headers.get("x-a2a-data-classification")
        or reply_meta.get("dataClassification")
        or reply_meta.get("data_classification")
        or msg_meta.get("dataClassification")
        or msg_meta.get("data_classification")
    )
    has_free_text, has_non_data_parts, has_structured_data = _classify_message_parts(reply_message)
    attestations = _attestations()
    source_phi = await asyncio.to_thread(_tenant_is_phi, auth.tenant_id)
    target_phi = await asyncio.to_thread(_tenant_is_phi, target_tenant)
    attended = bool(body.get("attended", False))

    grant = await asyncio.to_thread(a2a_grants.get_active_grant, auth.tenant_id, target_tenant)
    explicit_target = str(
        body.get("target")
        or body.get("targetAgent")
        or reply_meta.get("targetAgent")
        or reply_meta.get("target_agent")
        or ""
    ).strip()
    effective_target = explicit_target or (
        grant.allowed_target_agents[0] if grant and grant.allowed_target_agents else ""
    )
    corr = _correlation_id(request)
    decision = await asyncio.to_thread(
        a2a_grants.evaluate_handoff,
        from_tenant=auth.tenant_id,
        to_tenant=target_tenant,
        caller_agent=caller_agent,
        target_agent=effective_target,
        presented_attestations=attestations,
        attended=attended,
        grant=grant,
        message_classification=str(msg_classification) if msg_classification is not None else None,
        source_tenant_phi=source_phi,
        target_tenant_phi=target_phi,
        has_free_text=has_free_text,
        has_structured_data=has_structured_data,
        has_non_data_parts=has_non_data_parts,
        data_payloads=[p.data for p in reply_message.parts if p.data is not None],
        is_reply=True,
        check_skill=False,
    )
    if not decision.allowed or decision.grant is None:
        status_code, err_code = _classify_decision_denial(decision.reason)
        audited(
            request,
            "a2a.bridge.reply",
            action=f"{auth.tenant_id}->{target_tenant}:{task_id}",
            status="denied",
            grant_id=decision.grant.id if decision.grant else None,
            task_id=task_id,
            correlation_id=corr,
            reason=decision.reason,
        )
        return JSONResponse(
            status_code=status_code,
            content={"error": err_code, "message": decision.reason},
        )

    matched_grant = decision.grant
    if (
        matched_grant.data_classification == "non_phi"
        and reply_message.context_id
        and not _is_valid_uuid_str(reply_message.context_id)
    ):
        audited(
            request,
            "a2a.bridge.reply",
            action=f"{auth.tenant_id}->{target_tenant}:{task_id}",
            status="denied",
            grant_id=matched_grant.id,
            task_id=task_id,
            correlation_id=corr,
            reason="non_phi_invalid_context_id",
        )
        return JSONResponse(
            status_code=422,
            content={
                "error": "non_phi_invalid_context_id",
                "message": "non_phi grants require contextId to be a valid UUID",
            },
        )
    if matched_grant.data_classification == "non_phi" and any(
        not _is_valid_uuid_str(str(tid)) for tid in (reply_message.reference_task_ids or [])
    ):
        audited(
            request,
            "a2a.bridge.reply",
            action=f"{auth.tenant_id}->{target_tenant}:{task_id}",
            status="denied",
            grant_id=matched_grant.id,
            task_id=task_id,
            correlation_id=corr,
            reason="non_phi_invalid_reference_task_ids",
        )
        return JSONResponse(
            status_code=422,
            content={
                "error": "non_phi_invalid_reference_task_ids",
                "message": "non_phi grants require referenceTaskIds entries to be valid UUIDs",
            },
        )
    raw_cfg = body.get("configuration")
    cfg_dict: dict[str, Any] = dict(raw_cfg) if isinstance(raw_cfg, dict) else {}
    return_immediately = bool(cfg_dict.get("returnImmediately", False))
    raw_wait = (
        body["waitSeconds"]
        if "waitSeconds" in body
        else (
            cfg_dict["waitSeconds"] if "waitSeconds" in cfg_dict else reply_meta.get("waitSeconds")
        )
    )
    parsed_wait = _parse_wait_seconds(raw_wait)
    wait_s = 0 if return_immediately else (parsed_wait if parsed_wait is not None else 60)
    reply_timeout = max(30.0, float(wait_s) + 15.0)
    forward_body = {
        k: v
        for k, v in body.items()
        if k not in {"targetTenant", "target_tenant", "target", "targetAgent", "attended"}
    }
    if matched_grant.data_classification == "non_phi":
        safe_reply_meta: dict[str, Any] = {}
        if parsed_wait is not None:
            safe_reply_meta["waitSeconds"] = parsed_wait
        if effective_target:
            safe_reply_meta["targetAgent"] = effective_target
        if msg_classification:
            safe_reply_meta["dataClassification"] = str(msg_classification)
        forward_body["metadata"] = safe_reply_meta
        safe_msg_meta = (
            {"dataClassification": str(msg_classification)} if msg_classification else None
        )
        forward_body["message"] = reply_message.model_copy(
            update={"metadata": safe_msg_meta}
        ).to_wire_dict()
    status, answer = await _engine_client.engine_request(
        "POST",
        f"/a2a/v1/tasks/{task_id}:reply",
        json=forward_body,
        extra_headers={
            "X-Correlation-Id": corr,
            "X-A2A-Caller-Tenant": auth.tenant_id,
            "X-A2A-Caller-Agent": caller_agent,
            "X-A2A-Grant-Id": matched_grant.id,
        },
        scopes=_ENGINE_A2A_SCOPES,
        timeout=reply_timeout,
        tenant=target_tenant,
    )
    response_redacted = False
    if status == 200 and matched_grant.data_classification == "non_phi" and target_phi:
        answer, response_redacted = _redact_non_phi_task_response(answer)
        if response_redacted:
            logger.warning(
                "Redacted non-data callee response fields on reply task %s (%s -> %s)",
                sanitize_log(task_id),
                sanitize_log(auth.tenant_id),
                sanitize_log(target_tenant),
            )
    audited(
        request,
        "a2a.bridge.reply",
        action=f"{auth.tenant_id}->{target_tenant}:{task_id}",
        status="ok" if status == 200 else "error",
        grant_id=matched_grant.id,
        task_id=task_id,
        correlation_id=corr,
        http_status=status,
        response_redacted=True if response_redacted else None,
    )
    return JSONResponse(status_code=status, content=answer)


@router.post("/tasks/{task_id}:cancel")
async def proxy_cross_tenant_cancel(task_id: str, request: Request) -> JSONResponse:
    """Proxy a caller's cancel request to a remote cell engine after verifying active grant."""
    auth = _require_a2a_engine(request)
    caller_agent = _require_a2a_caller_agent(auth)
    _check_uuid(task_id)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}

    target_tenant = str(
        request.query_params.get("target_tenant")
        or body.get("targetTenant")
        or body.get("target_tenant")
        or ""
    ).strip()
    if not target_tenant or target_tenant == auth.tenant_id:
        raise HTTPException(status_code=422, detail="cross-tenant targetTenant is required")

    grant = await asyncio.to_thread(a2a_grants.get_active_grant, auth.tenant_id, target_tenant)
    if grant is None:
        raise HTTPException(status_code=403, detail="no active handoff grant for target tenant")
    if caller_agent not in grant.allowed_caller_agents:
        raise HTTPException(status_code=403, detail="caller agent not permitted by grant")

    corr = _correlation_id(request)
    if grant.data_classification == "non_phi":
        # Never forward caller free-text `reason` or arbitrary metadata across a
        # non_phi boundary (callee would persist `reason` into `status_message`).
        forward_body: dict[str, Any] = {"metadata": {}}
    else:
        forward_body = {
            k: v for k, v in body.items() if k not in {"targetTenant", "target_tenant", "reason"}
        }
        if body.get("reason"):
            meta = dict(forward_body.get("metadata") or {})
            meta.setdefault("reason", str(body["reason"]))
            forward_body["metadata"] = meta

    status, answer = await _engine_client.engine_request(
        "POST",
        f"/a2a/v1/tasks/{task_id}:cancel",
        json=forward_body,
        extra_headers={
            "X-Correlation-Id": corr,
            "X-A2A-Caller-Tenant": auth.tenant_id,
            "X-A2A-Caller-Agent": caller_agent,
            "X-A2A-Grant-Id": grant.id,
        },
        scopes=_ENGINE_A2A_SCOPES,
        tenant=target_tenant,
    )
    response_redacted = False
    if status == 200 and grant.data_classification == "non_phi":
        target_phi = await asyncio.to_thread(_tenant_is_phi, target_tenant)
        if target_phi:
            answer, response_redacted = _redact_non_phi_task_response(answer)
            if response_redacted:
                logger.warning(
                    "Redacted non-data callee response fields on cancel task %s (%s -> %s)",
                    sanitize_log(task_id),
                    sanitize_log(auth.tenant_id),
                    sanitize_log(target_tenant),
                )
    audited(
        request,
        "a2a.bridge.cancel",
        action=f"{auth.tenant_id}->{target_tenant}:{task_id}",
        status="ok" if status == 200 else "error",
        grant_id=grant.id,
        task_id=task_id,
        correlation_id=corr,
        http_status=status,
        response_redacted=True if response_redacted else None,
    )
    return JSONResponse(status_code=status, content=answer)


# ── Callee Callback -> Caller Proxy Update + Valkey Wakeup ──────────────────


def _apply_callback_sync(
    *,
    callee_tenant_id: str,
    caller_tenant_id: str,
    proxy_task_id: str,
    new_state: TaskState,
    status_message: str | None,
    raw_artifacts: list[Any],
    raw_history: list[Any],
    correlation_id: str | None,
    callee_agent_id: str,
) -> Task:
    from robothor.db.connection import tenant_scope
    from robothor.events.bus import publish

    with tenant_scope(caller_tenant_id):
        existing = a2a_store.get_task(proxy_task_id, tenant_id=caller_tenant_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="outbound proxy task not found")
        meta = existing.metadata or {}
        if meta.get("direction") != "outbound" or meta.get("calleeTenantId") != callee_tenant_id:
            raise HTTPException(status_code=403, detail="callback tenant does not match task")

        seen_msg_ids = {m.message_id for m in existing.history}
        for raw_msg in raw_history:
            if not isinstance(raw_msg, dict):
                continue
            try:
                msg = Message.model_validate(raw_msg)
            except Exception:
                continue
            if msg.message_id not in seen_msg_ids:
                a2a_store.append_message(proxy_task_id, msg, tenant_id=caller_tenant_id)
                seen_msg_ids.add(msg.message_id)

        seen_art_ids = {a.artifact_id for a in existing.artifacts}
        for raw_art in raw_artifacts:
            if not isinstance(raw_art, dict):
                continue
            try:
                art = Artifact.model_validate(raw_art)
            except Exception:
                continue
            if art.artifact_id not in seen_art_ids:
                a2a_store.append_artifact(proxy_task_id, art, tenant_id=caller_tenant_id)
                seen_art_ids.add(art.artifact_id)

        updated = existing
        if existing.status.state != new_state and existing.status.state not in TERMINAL_STATES:
            try:
                updated = a2a_store.update_task_state(
                    proxy_task_id,
                    new_state,
                    tenant_id=caller_tenant_id,
                    status_message=status_message,
                )
            except InvalidStateTransitionError:
                updated = a2a_store.get_task(proxy_task_id, tenant_id=caller_tenant_id) or existing

    publish(
        "a2a",
        "task.updated",
        {
            "task_id": proxy_task_id,
            "context_id": updated.context_id,
            "caller_agent_id": str(meta.get("callerAgentId") or ""),
            "callee_agent_id": callee_agent_id or str(meta.get("calleeAgentId") or ""),
            "state": updated.status.state.value,
            "direction": "outbound",
        },
        source="a2a_bridge",
        actor=callee_agent_id or callee_tenant_id,
        correlation_id=correlation_id,
        tenant_id=caller_tenant_id,
    )
    return updated


@router.post("/callback")
async def receive_callee_callback(request: Request) -> JSONResponse:
    """Receive an inbound task update from a callee cell engine and wake up the caller."""
    auth = _require_a2a_engine(request)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid JSON body") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")

    caller_tenant = str(body.get("caller_tenant_id") or "").strip()
    proxy_task_id = str(body.get("caller_task_id") or body.get("task_id") or "").strip()
    raw_state = str(body.get("state") or "").strip()
    if not caller_tenant or not proxy_task_id or not raw_state:
        raise HTTPException(
            status_code=422, detail="caller_tenant_id, caller_task_id, and state are required"
        )
    try:
        new_state = TaskState(raw_state)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"invalid task state: {raw_state!r}") from None

    corr = _correlation_id(request, fallback=body.get("correlation_id"))
    callee_phi = await asyncio.to_thread(_tenant_is_phi, auth.tenant_id)
    response_redacted = False
    if callee_phi:
        try:
            cb_grant = await asyncio.to_thread(
                a2a_grants.get_active_grant, caller_tenant, auth.tenant_id
            )
        except Exception:
            cb_grant = None
        if cb_grant is None or cb_grant.data_classification == "non_phi":
            body, response_redacted = _redact_non_phi_callback_body(body)
            if response_redacted:
                logger.warning(
                    "Redacted non-data callee callback fields on task %s (%s -> %s)",
                    sanitize_log(proxy_task_id),
                    sanitize_log(auth.tenant_id),
                    sanitize_log(caller_tenant),
                )

    updated = await asyncio.to_thread(
        _apply_callback_sync,
        callee_tenant_id=auth.tenant_id,
        caller_tenant_id=caller_tenant,
        proxy_task_id=proxy_task_id,
        new_state=new_state,
        status_message=body.get("status_message"),
        raw_artifacts=list(body.get("artifacts") or []),
        raw_history=list(body.get("history") or []),
        correlation_id=corr,
        callee_agent_id=str(body.get("callee_agent_id") or auth.agent_id or ""),
    )
    audited(
        request,
        "a2a.bridge.callback",
        action=f"{auth.tenant_id}->{caller_tenant}:{proxy_task_id}",
        status="ok",
        audit_tenant_id=caller_tenant,
        task_id=proxy_task_id,
        state=updated.status.state.value,
        correlation_id=corr,
        response_redacted=True if response_redacted else None,
    )
    return JSONResponse({"ok": True, "task_id": proxy_task_id, "state": updated.status.state.value})


# ── Root-Admin Grant CRUD ───────────────────────────────────────────────────


@router.get("/grants")
async def list_handoff_grants_api(
    request: Request,
    from_tenant_id: str | None = None,
    to_tenant_id: str | None = None,
    direction: str | None = None,
    active_only: bool = True,
) -> dict[str, Any]:
    require_root_operator(request)
    rows = await asyncio.to_thread(
        a2a_grants.list_handoff_grants,
        from_tenant_id=from_tenant_id,
        to_tenant_id=to_tenant_id,
        direction=direction,
        active_only=active_only,
    )
    return {"grants": [g.to_dict() for g in rows]}


@router.post("/grants")
async def upsert_handoff_grant_api(request: Request) -> dict[str, Any]:
    actor = require_root_operator(request)
    auth = request.state.auth
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid JSON body") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")

    try:
        grant = await asyncio.to_thread(
            a2a_grants.upsert_handoff_grant,
            from_tenant_id=str(body.get("from_tenant_id") or ""),
            to_tenant_id=str(body.get("to_tenant_id") or ""),
            direction=str(body.get("direction") or ""),
            allowed_caller_agents=list(body.get("allowed_caller_agents") or []),
            allowed_target_agents=list(body.get("allowed_target_agents") or []),
            allowed_skills=list(body.get("allowed_skills") or []),
            data_classification=str(body.get("data_classification") or "non_phi"),
            input_schema=body.get("input_schema"),
            reply_schema=body.get("reply_schema"),
            allow_input_required=bool(body.get("allow_input_required", False)),
            required_attestations=list(body.get("required_attestations") or []),
            allow_unattended=bool(body.get("allow_unattended", False)),
            max_rpm=int(body.get("max_rpm", 30)),
            created_by=actor,
            expected_root=auth.tenant_id,
        )
    except (HandoffGrantError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    audited(
        request,
        "a2a.grant.upserted",
        action=f"{grant.from_tenant_id}->{grant.to_tenant_id}:{grant.direction}",
        grant_id=grant.id,
        from_tenant_id=grant.from_tenant_id,
        to_tenant_id=grant.to_tenant_id,
        direction=grant.direction,
    )
    return {"grant": grant.to_dict()}


@router.delete("/grants")
async def revoke_handoff_grant_api(
    request: Request,
    from_tenant_id: str,
    to_tenant_id: str,
    direction: str,
) -> dict[str, Any]:
    actor = require_root_operator(request)
    auth = request.state.auth
    try:
        revoked = await asyncio.to_thread(
            a2a_grants.revoke_handoff_grant,
            from_tenant_id=from_tenant_id,
            to_tenant_id=to_tenant_id,
            direction=direction,
            actor=actor,
            expected_root=auth.tenant_id,
        )
    except HandoffGrantError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    if not revoked:
        raise HTTPException(status_code=404, detail="active handoff grant not found")

    audited(
        request,
        "a2a.grant.revoked",
        action=f"{from_tenant_id}->{to_tenant_id}:{direction}",
        from_tenant_id=from_tenant_id,
        to_tenant_id=to_tenant_id,
        direction=direction,
    )
    return {
        "revoked": True,
        "from_tenant_id": from_tenant_id,
        "to_tenant_id": to_tenant_id,
        "direction": direction,
    }
