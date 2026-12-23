"""A2A v1.0 agent tools — discover, delegate, reply, and inspect/cancel tasks."""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from robothor.a2a.card import compile_agent_card
from robothor.a2a.dispatcher import (
    MAX_WAIT_SECONDS,
    A2AError,
    get_dispatcher,
)
from robothor.a2a.models import Message, MessageRole, Part, TaskState
from robothor.a2a.store import InvalidStateTransitionError
from robothor.constants import DEFAULT_TENANT
from robothor.engine.config import load_all_manifests, manifest_to_agent_config

if TYPE_CHECKING:
    from robothor.engine.tools.dispatch import ToolContext

logger = logging.getLogger(__name__)

HANDLERS: dict[str, Any] = {}

_NO_DISPATCHER = {"error": "a2a_dispatcher_unavailable"}


def _tenant(ctx: ToolContext) -> str:
    return getattr(ctx, "tenant_id", "") or DEFAULT_TENANT


def _manifest_dir(ctx: ToolContext) -> Path:
    disp = get_dispatcher()
    if disp is not None and getattr(disp, "config", None) is not None:
        return Path(disp.config.manifest_dir)
    ws = getattr(ctx, "workspace", "")
    if ws:
        return Path(ws) / "docs" / "agents"
    from robothor.engine.config import EngineConfig

    return EngineConfig.from_env().manifest_dir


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


async def _handle_a2a_discover(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """List locally exposed A2A agents and their advertised skills."""
    scope = str(args.get("scope") or "local").strip().lower()
    if scope not in {"local", "federation", "all"}:
        return {"error": f"invalid scope {scope!r}; expected 'local', 'federation', or 'all'"}

    tag = str(args.get("tag") or "").strip() or None
    agent_id = str(args.get("agent_id") or "").strip() or None

    disp = get_dispatcher()
    base_url = getattr(disp, "base_url", "") or "http://127.0.0.1:18800"
    agents = await asyncio.to_thread(
        _discover_local_sync,
        _manifest_dir(ctx),
        base_url,
        _tenant(ctx),
        tag=tag,
        agent_id=agent_id,
    )
    return {"scope": scope, "agents": agents}


async def _handle_a2a_delegate(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Send an A2A v1.0 task message to an exposed local agent."""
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

    # Auto-generate a UUID idempotency key when omitted so retries can safely replay.
    idempotency_key = str(args.get("idempotency_key") or "").strip() or str(uuid.uuid4())
    crm_task_id = str(args.get("crm_task_id") or "").strip() or None

    msg = Message(
        role=MessageRole.ROLE_USER,
        parts=parts,
        context_id=str(args.get("context_id") or "").strip() or None,
        reference_task_ids=ref_ids,
    )
    try:
        task = await disp.send_message(
            target_agent_id=target,
            message=msg,
            caller_agent_id=getattr(ctx, "agent_id", "") or "unknown",
            tenant_id=_tenant(ctx),
            context_id=msg.context_id,
            correlation_id=getattr(ctx, "trace_id", "") or None,
            idempotency_key=idempotency_key,
            skill_id=str(args.get("skill") or "").strip() or None,
            crm_task_id=crm_task_id,
            wait_seconds=wait_seconds,
        )
    except (A2AError, ValueError) as exc:
        return {"error": str(exc)}
    return {"task": task.to_wire_dict()}


async def _handle_a2a_reply(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Reply to an existing A2A v1.0 task (continue multi-turn or request input)."""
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
    msg = Message(role=role, parts=parts, task_id=task_id)

    try:
        task = await disp.reply_task(
            task_id,
            msg,
            caller_agent_id=getattr(ctx, "agent_id", "") or "unknown",
            tenant_id=_tenant(ctx),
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

    caller_agent = getattr(ctx, "agent_id", "") or "unknown"
    cancel = bool(args.get("cancel", False))
    if cancel:
        reason = str(args.get("reason") or "").strip() or None
        try:
            task = await disp.cancel_task(
                task_id,
                caller_agent_id=caller_agent,
                tenant_id=_tenant(ctx),
                reason=reason,
                allow_privileged=False,
            )
        except (A2AError, InvalidStateTransitionError, PermissionError) as exc:
            return {"error": str(exc)}
        return {"task": task.to_wire_dict()}

    try:
        task_opt = await disp.get_task(
            task_id,
            tenant_id=_tenant(ctx),
            caller_agent_id=caller_agent,
            allow_privileged=False,
        )
    except PermissionError as exc:
        return {"error": str(exc)}
    if task_opt is None:
        return {"error": f"unknown task: {task_id}"}
    return {"task": task_opt.to_wire_dict()}


HANDLERS["a2a_discover"] = _handle_a2a_discover
HANDLERS["a2a_delegate"] = _handle_a2a_delegate
HANDLERS["a2a_reply"] = _handle_a2a_reply
HANDLERS["a2a_task_status"] = _handle_a2a_task_status
