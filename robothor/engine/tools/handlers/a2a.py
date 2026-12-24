"""A2A v1.0 agent tools — discover, delegate, reply, and inspect/cancel tasks.

Supports both intra-cell (local) and cross-tenant (org) delegation via Bridge
using ``<agent>``, ``parent:<agent>``, and ``<tenant>:<agent>`` target syntax.
All DB, manifest, token-minting, and audit calls execute off the event loop.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from robothor.a2a import store as a2a_store
from robothor.a2a.card import compile_agent_card
from robothor.a2a.dispatcher import (
    MAX_WAIT_SECONDS,
    A2AError,
    _current_a2a_context,
    get_dispatcher,
)
from robothor.a2a.grants import SCOPE_A2A_BRIDGE
from robothor.a2a.models import (
    TERMINAL_STATES,
    Artifact,
    Message,
    MessageRole,
    Part,
    Task,
    TaskState,
)
from robothor.a2a.store import InvalidStateTransitionError
from robothor.constants import DEFAULT_TENANT
from robothor.engine.config import load_all_manifests, manifest_to_agent_config

if TYPE_CHECKING:
    from robothor.engine.tools.dispatch import ToolContext

logger = logging.getLogger(__name__)

HANDLERS: dict[str, Any] = {}

_NO_DISPATCHER = {"error": "a2a_dispatcher_unavailable"}
_A2A_BRIDGE_SCOPES = ("bridge:read", "bridge:write", SCOPE_A2A_BRIDGE)


def _tenant(ctx: ToolContext) -> str:
    return getattr(ctx, "tenant_id", "") or DEFAULT_TENANT


def _caller_agent(ctx: ToolContext) -> str:
    return getattr(ctx, "agent_id", "") or "unknown"


def _manifest_dir(ctx: ToolContext) -> Path:
    disp = get_dispatcher()
    if disp is not None and getattr(disp, "config", None) is not None:
        return Path(disp.config.manifest_dir)
    ws = getattr(ctx, "workspace", "")
    if ws:
        return Path(ws) / "docs" / "agents"
    from robothor.engine.config import EngineConfig

    return EngineConfig.from_env().manifest_dir


def _is_attended(ctx: ToolContext) -> bool:
    try:
        from robothor.engine.run_identity import is_attended
        from robothor.engine.session_registry import lookup

        session = lookup(ctx.run_id) if getattr(ctx, "run_id", "") else None
        run = getattr(session, "run", None)
        return run is not None and is_attended(run, getattr(ctx, "identity", None))
    except Exception:
        return False


def _submit_outbound_audit(
    actor: str,
    details: dict[str, Any],
    *,
    status: str = "ok",
) -> None:
    """Queue an outbound A2A audit row off the event loop. Never raises."""
    try:
        from robothor.audit.logger import log_event
        from robothor.engine.event_writer import get_event_writer

        get_event_writer().submit(
            log_event,
            event_type="a2a.outbound.task",
            action="delegate_cross_tenant",
            category="a2a",
            actor=actor or "unknown",
            details=details,
            status=status,
        )
    except Exception:
        logger.debug("A2A outbound audit submit skipped", exc_info=True)


def _bridge_url(path: str) -> str:
    from robothor.config import get_config
    from robothor.services import get_service_url

    return get_service_url("bridge", path) or f"{get_config().bridge_url}{path}"


def _build_bridge_headers(ctx: ToolContext, extra: dict[str, str] | None = None) -> dict[str, str]:
    from robothor.engine.tools.service_client import bridge_headers

    agent_id = _caller_agent(ctx)
    headers = dict(
        bridge_headers(
            f"engine:{agent_id}",
            _tenant(ctx),
            scopes=_A2A_BRIDGE_SCOPES,
            agent_id=agent_id,
        )
    )
    trace_id = getattr(ctx, "trace_id", "") or ""
    if trace_id:
        headers["X-Correlation-Id"] = trace_id
    if extra:
        headers.update({k: v for k, v in extra.items() if k.lower() != "authorization" and v})
    return headers


async def _bridge_request(
    method: str,
    path: str,
    ctx: ToolContext,
    *,
    params: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, Any]:
    """Send one async HTTP request to Bridge with A2A service credentials."""
    from robothor.http_clients import shared_async_client

    headers = await asyncio.to_thread(_build_bridge_headers, ctx, extra_headers)
    client = shared_async_client("service_client")
    try:
        resp = await client.request(
            method,
            _bridge_url(path),
            params=params,
            json=body,
            headers=headers,
            timeout=timeout,
        )
    except httpx.HTTPError as exc:
        logger.warning("A2A bridge request %s %s failed (%s)", method, path, type(exc).__name__)
        return 0, {"error": f"bridge request failed ({type(exc).__name__})"}
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, {"error": "bridge returned a non-JSON response"}


def _resolve_parent_tenant_sync(tenant_id: str) -> str | None:
    """Return the direct parent tenant ID of *tenant_id*, or None if root/unknown."""
    import psycopg2.extras

    from robothor.db.connection import get_connection
    from robothor.tenancy.root_shell import tenant_ancestry

    with (
        get_connection() as conn,
        conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur,
    ):
        ancestry = tenant_ancestry(cur, tenant_id)
        return ancestry[1] if len(ancestry) >= 2 else None


def _discover_local_sync(
    manifest_dir: Path,
    base_url: str,
    tenant_id: str,
    *,
    tag: str | None = None,
    agent_id: str | None = None,
) -> list[dict[str, Any]]:
    wanted_tag = tag.strip().lower() if tag else None
    wanted_agent = agent_id.strip() if agent_id else None
    results: list[dict[str, Any]] = []

    for raw in load_all_manifests(manifest_dir):
        cfg = manifest_to_agent_config(raw)
        if not cfg.a2a.exposed:
            continue
        if wanted_agent and cfg.id != wanted_agent:
            continue
        card = compile_agent_card(cfg, base_url=base_url, tenant_id=tenant_id)
        if wanted_tag:
            skill_tags = {t.lower() for s in card.skills for t in s.tags}
            if wanted_tag not in skill_tags:
                continue
        results.append(
            {
                "agent_id": cfg.id,
                "visibility": cfg.a2a.visibility,
                "card": card.to_wire_dict(),
            }
        )
    results.sort(key=lambda item: item["agent_id"])
    return results


def _listing(entry: dict[str, Any]) -> dict[str, Any]:
    """One agent as a line in a list of colleagues: who it is and what to ask it.

    A full card is about a thousand characters of protocol detail, so a handful of them
    outgrew what a model is shown of a tool's answer and the rest went unseen.
    """
    card = entry.get("card")
    if not isinstance(card, dict):
        return entry
    line = {key: value for key, value in entry.items() if key != "card"}
    line["name"] = card.get("name")
    skills = [
        {"id": skill.get("id"), "description": skill.get("description") or skill.get("name")}
        for skill in card.get("skills") or []
        if isinstance(skill, dict)
    ]
    if skills:
        line["skills"] = skills
    else:
        line["description"] = card.get("description")
    return line


async def _handle_a2a_discover(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """List exposed A2A agents locally and/or across granted org tenants.

    A list names each agent and what to ask it; ``agent_id`` answers that agent's full card.
    """
    scope = str(args.get("scope") or "local").strip().lower()
    if scope not in {"local", "org", "federation", "all"}:
        return {
            "error": f"invalid scope {scope!r}; expected 'local', 'org', 'federation', or 'all'"
        }

    tag = str(args.get("tag") or "").strip() or None
    agent_id = str(args.get("agent_id") or "").strip() or None
    target_tenant = str(args.get("tenant") or "").strip() or None
    own_tenant = _tenant(ctx)

    agents: list[dict[str, Any]] = []
    if scope in {"local", "all"} and (target_tenant is None or target_tenant == own_tenant):
        disp = get_dispatcher()
        base_url = getattr(disp, "base_url", "") or "http://127.0.0.1:18800"
        local_agents = await asyncio.to_thread(
            _discover_local_sync,
            _manifest_dir(ctx),
            base_url,
            own_tenant,
            tag=tag,
            agent_id=agent_id,
        )
        asker = _caller_agent(ctx)
        agents.extend(a for a in local_agents if agent_id or a["agent_id"] != asker)

    if scope in {"org", "all"}:
        params: dict[str, str] = {}
        if target_tenant and target_tenant != own_tenant:
            params["tenant"] = target_tenant
        if tag:
            params["tag"] = tag
        status, body = await _bridge_request(
            "GET", "/api/a2a/v1/agents", ctx, params=params or None, timeout=15.0
        )
        if status == 200 and isinstance(body, dict):
            remote_agents = body.get("agents") or []
            for entry in remote_agents:
                if not isinstance(entry, dict):
                    continue
                aid = str(entry.get("agent_id") or entry.get("agentId") or "")
                if agent_id and aid != agent_id:
                    continue
                if tag:
                    card = entry.get("card") if isinstance(entry.get("card"), dict) else entry
                    skills = card.get("skills") if isinstance(card, dict) else []
                    tags = {
                        str(t).lower()
                        for s in (skills or [])
                        if isinstance(s, dict)
                        for t in (s.get("tags") or [])
                    }
                    if tag.lower() not in tags:
                        continue
                agents.append(entry)
        elif scope == "org":
            detail = (
                body.get("error") or body.get("detail") or body.get("message")
                if isinstance(body, dict)
                else f"HTTP {status}"
            )
            return {"error": f"cross-tenant A2A discovery failed: {detail}"}

    if agent_id is None:
        agents = [_listing(entry) for entry in agents]
    return {"scope": scope, "agents": agents}


def _unwrap_task_payload(body: dict[str, Any]) -> dict[str, Any]:
    """Unwrap A2A v1.0 ``SendMessageResponse`` (``{"task": {...}}``) or bare Task dict."""
    inner = body.get("task")
    return inner if isinstance(inner, dict) else body


def _sync_remote_task_into_local_sync(
    local_task_id: str,
    remote_body: dict[str, Any],
    *,
    tenant_id: str,
    remote_task_id: str | None = None,
) -> Task:
    """Mirror remote task state, artifacts, and messages onto the local outbound handle."""
    task_body = _unwrap_task_payload(remote_body)
    current = a2a_store.get_task(local_task_id, tenant_id=tenant_id)
    if current is None:
        raise KeyError(f"Unknown local outbound task: {local_task_id}")

    seen_msg_ids = {m.message_id for m in current.history}
    for raw_msg in task_body.get("history") or []:
        if not isinstance(raw_msg, dict):
            continue
        try:
            msg = Message.model_validate(raw_msg)
        except Exception:
            continue
        if msg.message_id not in seen_msg_ids:
            a2a_store.append_message(local_task_id, msg, tenant_id=tenant_id)
            seen_msg_ids.add(msg.message_id)

    seen_art_ids = {a.artifact_id for a in current.artifacts}
    for raw_art in task_body.get("artifacts") or []:
        if not isinstance(raw_art, dict):
            continue
        try:
            art = Artifact.model_validate(raw_art)
        except Exception:
            continue
        if art.artifact_id not in seen_art_ids:
            a2a_store.append_artifact(local_task_id, art, tenant_id=tenant_id)
            seen_art_ids.add(art.artifact_id)

    raw_status = task_body.get("status")
    status_obj: dict[str, Any] = raw_status if isinstance(raw_status, dict) else {}
    raw_state = status_obj.get("state")
    target_state: TaskState | None = None
    if isinstance(raw_state, str):
        try:
            target_state = TaskState(raw_state)
        except ValueError:
            target_state = None

    patch_meta: dict[str, Any] = {}
    rid = remote_task_id or task_body.get("id")
    if rid:
        patch_meta["remoteTaskId"] = str(rid)
    if task_body.get("contextId"):
        patch_meta["remoteContextId"] = str(task_body["contextId"])

    if target_state is not None and target_state != current.status.state:
        try:
            return a2a_store.update_task_state(
                local_task_id,
                target_state,
                tenant_id=tenant_id,
                metadata_patch=patch_meta or None,
            )
        except InvalidStateTransitionError:
            pass

    if patch_meta and current.status.state not in TERMINAL_STATES:
        try:
            next_state = (
                TaskState.TASK_STATE_WORKING
                if current.status.state == TaskState.TASK_STATE_SUBMITTED
                else current.status.state
            )
            return a2a_store.update_task_state(
                local_task_id,
                next_state,
                tenant_id=tenant_id,
                metadata_patch=patch_meta,
            )
        except InvalidStateTransitionError:
            pass

    refreshed = a2a_store.get_task(local_task_id, tenant_id=tenant_id)
    return refreshed or current


async def _delegate_cross_tenant(
    *,
    target_tenant: str,
    remote_agent: str,
    msg: Message,
    ctx: ToolContext,
    skill_id: str | None,
    crm_task_id: str | None,
    idempotency_key: str,
    wait_seconds: int,
    data_classification: str | None,
) -> dict[str, Any]:
    caller_tenant = _tenant(ctx)
    caller_agent = _caller_agent(ctx)
    correlation_id = getattr(ctx, "trace_id", "") or str(uuid.uuid4())

    local_meta: dict[str, Any] = {}
    if data_classification:
        local_meta["dataClassification"] = data_classification

    create_kwargs: dict[str, Any] = {
        "tenant_id": caller_tenant,
        "caller_agent_id": caller_agent,
        "callee_agent_id": remote_agent,
        "caller_tenant_id": caller_tenant,
        "callee_tenant_id": target_tenant,
        "message": msg,
        "context_id": msg.context_id,
        "correlation_id": correlation_id,
        "idempotency_key": idempotency_key,
        "direction": "outbound",
        "skill_id": skill_id,
        "metadata": local_meta or None,
    }
    if crm_task_id is not None:
        create_kwargs["crm_task_id"] = crm_task_id

    local_task, created = await asyncio.to_thread(a2a_store.create_task, **create_kwargs)
    if not created:
        remote_accepted = bool((local_task.metadata or {}).get("remoteTaskId"))
        if (
            local_task.status.state
            in {
                TaskState.TASK_STATE_FAILED,
                TaskState.TASK_STATE_REJECTED,
            }
            and not remote_accepted
        ):
            # Retry the SAME outbound row using the ORIGINAL idempotency_key so
            # the remote callee's unique index deduplicates if a prior transport
            # drop happened after acceptance.
            local_task = await asyncio.to_thread(
                a2a_store.reset_outbound_for_retry,
                local_task.id,
                tenant_id=caller_tenant,
            )
        else:
            # Non-terminal, completed/canceled, or failed after callee accepted: return existing row.
            return {"task": local_task.to_wire_dict(), "created": False}

    extra_headers: dict[str, str] = {"X-Correlation-Id": correlation_id}
    active_ctx = _current_a2a_context.get()
    if isinstance(active_ctx, dict):
        hop_count = int(active_ctx.get("hop_count") or 0)
        call_chain = [str(x) for x in (active_ctx.get("call_chain") or ()) if x]
        extra_headers["X-A2A-Hop-Count"] = str(hop_count)
        if call_chain:
            extra_headers["X-A2A-Call-Chain"] = ",".join(call_chain)

    send_meta: dict[str, Any] = {
        "targetAgent": remote_agent,
        "targetTenant": target_tenant,
        "idempotencyKey": idempotency_key,
        "correlationId": correlation_id,
        "callerTaskId": local_task.id,
        "waitSeconds": wait_seconds,
    }
    if skill_id:
        send_meta["skillId"] = skill_id
    if crm_task_id:
        send_meta["crmTaskId"] = crm_task_id
    if data_classification:
        send_meta["dataClassification"] = data_classification

    req_body: dict[str, Any] = {
        "tenant": target_tenant,
        "message": msg.to_wire_dict(),
        "configuration": {"returnImmediately": wait_seconds == 0},
        "metadata": send_meta,
        "attended": _is_attended(ctx),
    }

    timeout = max(30.0, float(wait_seconds) + 15.0)
    status, resp_body = await _bridge_request(
        "POST",
        "/api/a2a/v1/message:send",
        ctx,
        body=req_body,
        extra_headers=extra_headers,
        timeout=timeout,
    )

    if status != 200 or not isinstance(resp_body, dict):
        err_msg = (
            str(resp_body.get("message") or resp_body.get("error") or resp_body.get("detail") or "")
            if isinstance(resp_body, dict)
            else ""
        ) or f"cross-tenant delegation failed (HTTP {status})"
        fail_state = (
            TaskState.TASK_STATE_REJECTED
            if status in (400, 403, 404, 409, 422, 429)
            else TaskState.TASK_STATE_FAILED
        )
        try:
            await asyncio.to_thread(
                a2a_store.update_task_state,
                local_task.id,
                fail_state,
                tenant_id=caller_tenant,
                status_message=err_msg,
            )
        except Exception:
            logger.debug("Failed updating rejected outbound task %s", local_task.id, exc_info=True)
        _submit_outbound_audit(
            caller_agent,
            {
                "task_id": local_task.id,
                "caller_tenant_id": caller_tenant,
                "callee_tenant_id": target_tenant,
                "callee_agent_id": remote_agent,
                "correlation_id": correlation_id,
                "http_status": status,
                "reason": err_msg,
            },
            status="denied" if status in (403, 409, 422, 429) else "error",
        )
        return {"error": err_msg}

    unwrapped = _unwrap_task_payload(resp_body)
    remote_task_id = str(unwrapped.get("id") or "")
    synced = await asyncio.to_thread(
        _sync_remote_task_into_local_sync,
        local_task.id,
        unwrapped,
        tenant_id=caller_tenant,
        remote_task_id=remote_task_id or None,
    )
    _submit_outbound_audit(
        caller_agent,
        {
            "task_id": local_task.id,
            "remote_task_id": remote_task_id,
            "caller_tenant_id": caller_tenant,
            "callee_tenant_id": target_tenant,
            "callee_agent_id": remote_agent,
            "correlation_id": correlation_id,
        },
        status="ok",
    )
    return {"task": synced.to_wire_dict(), "created": True}


async def _handle_a2a_delegate(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Send an A2A v1.0 task message to a local, parent, or sibling tenant agent."""
    disp = get_dispatcher()
    if disp is None:
        return dict(_NO_DISPATCHER)

    target = str(args.get("target") or "").strip()
    if not target:
        return {"error": "target is required"}

    text = str(args.get("message") or "").strip()
    data = args.get("data")
    parts: list[Part] = []
    if text:
        parts.append(Part(text=text))
    if data is not None:
        parts.append(Part(data=data, media_type="application/json"))
    if not parts:
        return {"error": "message or data is required"}

    ref_ids_raw = args.get("reference_task_ids") or []
    ref_ids = [str(x).strip() for x in ref_ids_raw if str(x).strip()]

    try:
        wait_seconds = max(0, min(int(args.get("wait_seconds") or 0), MAX_WAIT_SECONDS))
    except (TypeError, ValueError):
        return {"error": "wait_seconds must be an integer"}

    idempotency_key = str(args.get("idempotency_key") or "").strip() or str(uuid.uuid4())
    skill_id = str(args.get("skill") or "").strip() or None
    crm_task_id = str(args.get("crm_task_id") or "").strip() or None
    data_classification = str(args.get("data_classification") or "").strip().lower() or None

    msg = Message(
        role=MessageRole.ROLE_USER,
        parts=parts,
        context_id=str(args.get("context_id") or "").strip() or None,
        reference_task_ids=ref_ids,
    )

    if ":" in target:
        prefix, remote_agent = (part.strip() for part in target.split(":", 1))
        if not prefix or not remote_agent:
            return {"error": f"invalid cross-tenant target {target!r}"}
        own_tenant = _tenant(ctx)
        if prefix == "parent":
            parent_tenant = await asyncio.to_thread(_resolve_parent_tenant_sync, own_tenant)
            if not parent_tenant:
                return {"error": f"tenant '{own_tenant}' has no parent tenant"}
            target_tenant = parent_tenant
        else:
            target_tenant = prefix

        if target_tenant != own_tenant:
            return await _delegate_cross_tenant(
                target_tenant=target_tenant,
                remote_agent=remote_agent,
                msg=msg,
                ctx=ctx,
                skill_id=skill_id,
                crm_task_id=crm_task_id,
                idempotency_key=idempotency_key,
                wait_seconds=wait_seconds,
                data_classification=data_classification,
            )
        target = remote_agent

    try:
        task = await disp.send_message(
            target_agent_id=target,
            message=msg,
            caller_agent_id=_caller_agent(ctx),
            tenant_id=_tenant(ctx),
            context_id=msg.context_id,
            correlation_id=getattr(ctx, "trace_id", "") or None,
            idempotency_key=idempotency_key,
            skill_id=skill_id,
            crm_task_id=crm_task_id,
            wait_seconds=wait_seconds,
        )
    except (A2AError, ValueError) as exc:
        return {"error": str(exc)}
    return {"task": task.to_wire_dict()}


async def _handle_a2a_reply(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Reply to an existing A2A v1.0 task (local or cross-tenant outbound proxy)."""
    disp = get_dispatcher()
    if disp is None:
        return dict(_NO_DISPATCHER)

    task_id = str(args.get("task_id") or "").strip()
    if not task_id:
        return {"error": "task_id is required"}

    text = str(args.get("message") or "").strip()
    data = args.get("data")
    parts: list[Part] = []
    if text:
        parts.append(Part(text=text))
    if data is not None:
        parts.append(Part(data=data, media_type="application/json"))
    if not parts:
        return {"error": "message or data is required"}

    requested_state: TaskState | None = None
    raw_state = args.get("state")
    if raw_state:
        try:
            requested_state = TaskState(str(raw_state).strip())
        except ValueError:
            return {"error": f"invalid state: {raw_state!r}"}

    try:
        wait_seconds = max(0, min(int(args.get("wait_seconds") or 0), MAX_WAIT_SECONDS))
    except (TypeError, ValueError):
        return {"error": "wait_seconds must be an integer"}

    role = (
        MessageRole.ROLE_AGENT
        if requested_state
        in {
            TaskState.TASK_STATE_INPUT_REQUIRED,
            TaskState.TASK_STATE_AUTH_REQUIRED,
            TaskState.TASK_STATE_COMPLETED,
            TaskState.TASK_STATE_FAILED,
        }
        else MessageRole.ROLE_USER
    )
    data_classification = str(args.get("data_classification") or "").strip().lower() or None
    msg_meta = {"dataClassification": data_classification} if data_classification else None
    msg = Message(role=role, parts=parts, task_id=task_id, metadata=msg_meta)
    own_tenant = _tenant(ctx)
    caller_agent = _caller_agent(ctx)

    try:
        existing = await disp.get_task(
            task_id,
            tenant_id=own_tenant,
            caller_agent_id=caller_agent,
            allow_privileged=False,
        )
    except PermissionError as exc:
        return {"error": str(exc)}

    if existing is not None and (existing.metadata or {}).get("direction") == "outbound":
        meta = existing.metadata or {}
        target_tenant = str(meta.get("calleeTenantId") or "")
        remote_id = str(meta.get("remoteTaskId") or task_id)
        if not target_tenant:
            return {"error": "outbound task is missing calleeTenantId"}
        reply_meta: dict[str, Any] = {
            "waitSeconds": wait_seconds,
            "targetAgent": str(meta.get("calleeAgentId") or ""),
        }
        if data_classification:
            reply_meta["dataClassification"] = data_classification
        req_body: dict[str, Any] = {
            "targetTenant": target_tenant,
            "message": msg.to_wire_dict(),
            "configuration": {"returnImmediately": wait_seconds == 0},
            "metadata": reply_meta,
            "attended": _is_attended(ctx),
        }
        if requested_state is not None:
            req_body["state"] = requested_state.value
        status, resp_body = await _bridge_request(
            "POST",
            f"/api/a2a/v1/tasks/{remote_id}:reply",
            ctx,
            body=req_body,
            timeout=max(30.0, float(wait_seconds) + 15.0),
        )
        if status != 200 or not isinstance(resp_body, dict):
            detail = (
                resp_body.get("message") or resp_body.get("error") or resp_body.get("detail")
                if isinstance(resp_body, dict)
                else f"HTTP {status}"
            )
            return {"error": f"cross-tenant reply failed: {detail}"}
        await asyncio.to_thread(a2a_store.append_message, task_id, msg, tenant_id=own_tenant)
        synced = await asyncio.to_thread(
            _sync_remote_task_into_local_sync,
            task_id,
            resp_body,
            tenant_id=own_tenant,
            remote_task_id=remote_id,
        )
        return {"task": synced.to_wire_dict(), "created": True}

    try:
        task = await disp.reply_task(
            task_id,
            msg,
            caller_agent_id=caller_agent,
            tenant_id=own_tenant,
            requested_state=requested_state,
            wait_seconds=wait_seconds,
            allow_privileged=False,
        )
    except (A2AError, InvalidStateTransitionError, PermissionError) as exc:
        return {"error": str(exc)}
    return {"task": task.to_wire_dict()}


async def _handle_a2a_task_status(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Read an A2A task's status, messages, and artifacts — or cancel it when cancel=true."""
    disp = get_dispatcher()
    if disp is None:
        return dict(_NO_DISPATCHER)

    task_id = str(args.get("task_id") or "").strip()
    if not task_id:
        return {"error": "task_id is required"}

    own_tenant = _tenant(ctx)
    caller_agent = _caller_agent(ctx)
    cancel = bool(args.get("cancel", False))

    try:
        existing = await disp.get_task(
            task_id,
            tenant_id=own_tenant,
            caller_agent_id=caller_agent,
            allow_privileged=False,
        )
    except PermissionError as exc:
        return {"error": str(exc)}

    if existing is not None and (existing.metadata or {}).get("direction") == "outbound":
        meta = existing.metadata or {}
        target_tenant = str(meta.get("calleeTenantId") or "")
        remote_id = str(meta.get("remoteTaskId") or task_id)
        if target_tenant:
            if cancel:
                reason = str(args.get("reason") or "").strip() or None
                cancel_body: dict[str, Any] = {"targetTenant": target_tenant}
                if reason:
                    cancel_body["metadata"] = {"reason": reason}
                status, resp_body = await _bridge_request(
                    "POST",
                    f"/api/a2a/v1/tasks/{remote_id}:cancel",
                    ctx,
                    body=cancel_body,
                )
                if status != 200 or not isinstance(resp_body, dict):
                    detail = (
                        resp_body.get("message")
                        or resp_body.get("error")
                        or resp_body.get("detail")
                        if isinstance(resp_body, dict)
                        else f"HTTP {status}"
                    )
                    return {"error": f"cross-tenant cancel failed: {detail}"}
                synced = await asyncio.to_thread(
                    _sync_remote_task_into_local_sync,
                    task_id,
                    resp_body,
                    tenant_id=own_tenant,
                    remote_task_id=remote_id,
                )
                return {"task": synced.to_wire_dict(), "created": True}

            status, resp_body = await _bridge_request(
                "GET",
                f"/api/a2a/v1/tasks/{remote_id}",
                ctx,
                params={"target_tenant": target_tenant},
            )
            if status == 200 and isinstance(resp_body, dict):
                synced = await asyncio.to_thread(
                    _sync_remote_task_into_local_sync,
                    task_id,
                    resp_body,
                    tenant_id=own_tenant,
                    remote_task_id=remote_id,
                )
                return {"task": synced.to_wire_dict(), "created": True}
            return {"task": existing.to_wire_dict()}

    if cancel:
        reason = str(args.get("reason") or "").strip() or None
        try:
            task = await disp.cancel_task(
                task_id,
                caller_agent_id=caller_agent,
                tenant_id=own_tenant,
                reason=reason,
                allow_privileged=False,
            )
        except (A2AError, InvalidStateTransitionError, PermissionError) as exc:
            return {"error": str(exc)}
        return {"task": task.to_wire_dict()}

    if existing is None:
        return {"error": f"unknown task: {task_id}"}
    return {"task": existing.to_wire_dict()}


HANDLERS["a2a_discover"] = _handle_a2a_discover
HANDLERS["a2a_delegate"] = _handle_a2a_delegate
HANDLERS["a2a_reply"] = _handle_a2a_reply
HANDLERS["a2a_task_status"] = _handle_a2a_task_status
