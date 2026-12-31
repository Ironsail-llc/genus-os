"""CRM tool handlers — people, companies, notes, tasks, conversations, merge, metadata, notifications."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import TYPE_CHECKING, Any, cast

from robothor.constants import SANDBOX_DENIAL_PREFIX
from robothor.crm.models import json_safe
from robothor.crm.tool_ids import id_argument_error
from robothor.crm.validation import parse_follow_up_at, update_succeeded
from robothor.engine.runtime.effects import EffectIdentityError

if TYPE_CHECKING:
    from collections.abc import Callable

    from robothor.engine.tools.dispatch import ToolContext

logger = logging.getLogger(__name__)

HANDLERS: dict[str, Any] = {}

# Every CRM mutator — refused when ctx.is_benchmark, unless the run is scoped
# to the benchmark sandbox tenant AND the tool is sandbox-safe (see
# _sandbox_write_allowed). Mirrors _GWS_MUTATING_TOOLS (handlers/gws.py): a
# benchmark run otherwise materializes fixture text as real crm_tasks and
# notifications, which the briefing then reports as genuine events. Reads
# (get_task, list_tasks, search_records, …) stay allowed so benchmark prompts
# can inspect state.
#
# The people/company/note writers were added 2026-08-21. Until then the gate
# covered only the task tools, so `create_person` and `update_person` had no
# handler-level guard at all — they were kept out of benchmark runs purely by
# the harness deny-list, which is computed once per suite. A task that seeded
# no fixtures therefore ran with the sandbox write tools while NOT being scoped
# to the sandbox tenant, and could have written people rows straight into the
# production tenant. Belt and braces, both fastened.
_CRM_MUTATING_TOOLS: frozenset[str] = frozenset(
    {
        # People / companies / notes.
        "create_person",
        "update_person",
        "delete_person",
        "create_company",
        "update_company",
        "delete_company",
        "create_note",
        "update_note",
        "delete_note",
        "merge_people",
        "merge_contacts",
        "merge_companies",
        "set_affiliation",
        "resolve_person_by_identifier",
        "resolve_company_by_identifier",
        # Tasks.
        "create_task",
        "update_task",
        "resolve_task",
        "delete_task",
        "approve_task",
        "reject_task",
        "escalate_case",
        # Operator-facing / conversational.
        "send_notification",
        "ack_notification",
        "create_conversation",
        "create_message",
        "toggle_conversation_status",
    }
)


def _sandbox_write_allowed(name: str, ctx: ToolContext) -> bool:
    """Whether a benchmark run may perform this CRM write.

    Only in the dedicated sandbox tenant, and only for the tools listed in
    ``benchmark_sandbox.SANDBOX_WRITE_TOOLS``. A benchmark run in ANY other
    tenant is refused exactly as before — the tenant is what makes the write
    safe, not the fact that it is a benchmark. ``send_notification`` reaches a
    human and so is never in that set, whatever tenant it is called from.
    """
    from robothor.engine.benchmark_sandbox import SANDBOX_WRITE_TOOLS, sandbox_tenant_id

    return name in SANDBOX_WRITE_TOOLS and ctx.tenant_id == sandbox_tenant_id()


# ── Id validation at the tool boundary ───────────────────────────────────
#
# The tables and the check live in robothor.crm.tool_ids, because the same
# tools are dispatched from two places — this module for the agent fleet and
# robothor.api.mcp.handle_tool_call for the operator's own Claude sessions —
# and a guard that covers one dispatcher is the same mistake one file over.
# Every handler registered here is a CRM tool, so the check applies to all of
# them; the MCP dispatcher scopes it with tool_ids.CRM_TOOLS.


def _handler(name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        async def guarded(
            args: dict[str, Any],
            ctx: ToolContext,
            _fn: Callable[..., Any] = fn,
            _name: str = name,
        ) -> dict[str, Any]:
            if (
                _name in _CRM_MUTATING_TOOLS
                and ctx.is_benchmark
                and not _sandbox_write_allowed(_name, ctx)
            ):
                return {
                    "error": f"{SANDBOX_DENIAL_PREFIX} {_name} writes are disabled",
                    "guard": "is_benchmark",
                }
            bad_id = id_argument_error(_name, args)
            if bad_id is not None:
                return bad_id
            result = cast("dict[str, Any]", await _fn(args, ctx))
            failed = isinstance(result, dict) and (
                bool(result.get("error")) or result.get("success") is False
            )
            if failed and "candidates" not in result:
                # A full id with a made-up tail: name the record its first
                # characters match instead of a bare "not found". Only after a
                # failure, so an id that exists costs no extra query.
                from robothor.crm.short_ids import name_missing
                from robothor.engine.tools.dispatch import short_ids_restricted

                if not short_ids_restricted(ctx):
                    try:
                        named = await asyncio.to_thread(name_missing, _name, args, ctx.tenant_id)
                    except Exception:  # noqa: BLE001 - the original failure stands
                        logger.debug(
                            "short id lookup after a failed %s skipped", _name, exc_info=True
                        )
                        named = None
                    if named is not None:
                        return named
            return result

        HANDLERS[name] = guarded
        return fn

    return decorator


# ── People ──


@_handler("create_person")
async def _create_person(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import create_person

    person_id = await asyncio.to_thread(
        create_person,
        args.get("firstName", ""),
        args.get("lastName", ""),
        args.get("email"),
        args.get("phone"),
        tenant_id=ctx.tenant_id,
    )
    return (
        {"id": person_id, "firstName": args.get("firstName", "")}
        if person_id
        else {"error": "Failed to create person"}
    )


@_handler("get_person")
async def _get_person(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import get_person
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_identity_scope,
        scope_for_query,
    )

    _mode = data_scoping_mode()
    result = await asyncio.to_thread(
        get_person,
        args["id"],
        tenant_id=ctx.tenant_id,
        scope=scope_for_query(_mode, ctx.identity),
    )

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        _dropped = rows_dropped_by_identity_scope([result] if result else [], _obs_scope)
        log_would_drop(
            tool_name="get_person",
            user_id=ctx.user_id,
            scope=_obs_scope,
            dropped=_dropped,
            table="crm_people",
        )

    return result or {"error": "Person not found"}


@_handler("update_person")
async def _update_person(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import update_person

    pid = args.get("id", "")
    field_map = {
        "firstName": "first_name",
        "lastName": "last_name",
        "email": "email",
        "phone": "phone",
        "jobTitle": "job_title",
        "city": "city",
        "companyId": "company_id",
        "linkedinUrl": "linkedin_url",
        "avatarUrl": "avatar_url",
        "doNotContact": "do_not_contact",
    }
    kwargs = {dal_key: args[k] for k, dal_key in field_map.items() if k in args and k != "id"}
    ok = await asyncio.to_thread(update_person, pid, tenant_id=ctx.tenant_id, **kwargs)
    return {"success": ok, "id": pid}


@_handler("list_people")
async def _list_people(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import list_people
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_identity_scope,
        scope_for_query,
    )

    _mode = data_scoping_mode()
    results = await asyncio.to_thread(
        list_people,
        search=args.get("search"),
        limit=args.get("limit", 20),
        tenant_id=ctx.tenant_id,
        scope=scope_for_query(_mode, ctx.identity),
    )

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        _dropped = rows_dropped_by_identity_scope(results, _obs_scope)
        log_would_drop(
            tool_name="list_people",
            user_id=ctx.user_id,
            scope=_obs_scope,
            dropped=_dropped,
            table="crm_people",
        )

    return {"people": results, "count": len(results)}


@_handler("delete_person")
async def _delete_person(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import delete_person

    ok = await asyncio.to_thread(delete_person, args["id"], tenant_id=ctx.tenant_id)
    return {"success": ok, "id": args["id"]}


# ── Companies ──


@_handler("create_company")
async def _create_company(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import create_company

    company_id = await asyncio.to_thread(
        create_company,
        name=args.get("name", ""),
        domain_name=args.get("domainName"),
        employees=args.get("employees"),
        address_street1=args.get("addressStreet1"),
        address_street2=args.get("addressStreet2"),
        address_city=args.get("addressCity"),
        address_state=args.get("addressState"),
        address_postcode=args.get("addressPostcode"),
        address_country=args.get("addressCountry"),
        address=args.get("address"),
        linkedin_url=args.get("linkedinUrl"),
        ideal_customer_profile=args.get("idealCustomerProfile", False),
        tenant_id=ctx.tenant_id,
    )
    return (
        {"id": company_id, "name": args.get("name", "")}
        if company_id
        else {"error": "Failed to create company"}
    )


@_handler("get_company")
async def _get_company(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import get_company

    return await asyncio.to_thread(get_company, args["id"], tenant_id=ctx.tenant_id) or {
        "error": "Company not found"
    }


@_handler("update_company")
async def _update_company(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import update_company

    cid = args.get("id", "")
    field_map = {
        "name": "name",
        "domainName": "domain_name",
        "employees": "employees",
        "addressStreet1": "address_street1",
        "addressStreet2": "address_street2",
        "addressCity": "address_city",
        "addressState": "address_state",
        "addressPostcode": "address_postcode",
        "addressCountry": "address_country",
        "address": "address",  # flat fallback — DAL maps to address_street1
        "linkedinUrl": "linkedin_url",
        "idealCustomerProfile": "ideal_customer_profile",
    }
    kwargs = {dal_key: args[k] for k, dal_key in field_map.items() if k in args and k != "id"}
    ok = await asyncio.to_thread(update_company, cid, tenant_id=ctx.tenant_id, **kwargs)
    return {"success": ok, "id": cid}


@_handler("list_companies")
async def _list_companies(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import list_companies

    results = await asyncio.to_thread(
        list_companies,
        search=args.get("search"),
        limit=args.get("limit", 50),
        tenant_id=ctx.tenant_id,
    )
    return {"companies": results, "count": len(results)}


@_handler("delete_company")
async def _delete_company(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import delete_company

    ok = await asyncio.to_thread(delete_company, args["id"], tenant_id=ctx.tenant_id)
    return {"success": ok, "id": args["id"]}


# ── Notes ──


@_handler("create_note")
async def _create_note(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import create_note
    from robothor.engine.runtime.note_recovery import note_options

    try:
        options = note_options(ctx, args)
    except EffectIdentityError as exc:
        return exc.refusal()

    note_id = await asyncio.to_thread(
        create_note,
        title=args.get("title", ""),
        body=args.get("body", ""),
        person_id=args.get("personId"),
        company_id=args.get("companyId"),
        tenant_id=ctx.tenant_id,
        **options,
    )
    if isinstance(note_id, dict):
        return note_id
    return (
        {"id": note_id, "title": args.get("title", "")}
        if note_id
        else {"error": "Failed to create note", "outcome_unknown": True, "retryable": False}
    )


@_handler("get_note")
async def _get_note(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import get_note
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_scope,
        scope_for_query,
    )

    _mode = data_scoping_mode()
    result = await asyncio.to_thread(
        get_note,
        args["id"],
        tenant_id=ctx.tenant_id,
        scope=scope_for_query(_mode, ctx.identity),
    )

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        _dropped = rows_dropped_by_scope([result] if result else [], _obs_scope)
        log_would_drop(
            tool_name="get_note",
            user_id=ctx.user_id,
            scope=_obs_scope,
            dropped=_dropped,
            table="crm_notes",
        )

    return result or {"error": "Note not found"}


@_handler("list_notes")
async def _list_notes(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import list_notes
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_scope,
        scope_for_query,
    )

    _mode = data_scoping_mode()
    results = await asyncio.to_thread(
        list_notes,
        person_id=args.get("personId"),
        company_id=args.get("companyId"),
        limit=args.get("limit", 50),
        tenant_id=ctx.tenant_id,
        scope=scope_for_query(_mode, ctx.identity),
    )

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        _dropped = rows_dropped_by_scope(results, _obs_scope)
        log_would_drop(
            tool_name="list_notes",
            user_id=ctx.user_id,
            scope=_obs_scope,
            dropped=_dropped,
            table="crm_notes",
        )

    return {"notes": results, "count": len(results)}


@_handler("update_note")
async def _update_note(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import update_note

    nid = args.get("id", "")
    field_map = {
        "title": "title",
        "body": "body",
        "personId": "person_id",
        "companyId": "company_id",
    }
    kwargs = {dal_key: args[k] for k, dal_key in field_map.items() if k in args and k != "id"}
    ok = await asyncio.to_thread(update_note, nid, tenant_id=ctx.tenant_id, **kwargs)
    return {"success": ok, "id": nid}


@_handler("delete_note")
async def _delete_note(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import delete_note

    ok = await asyncio.to_thread(delete_note, args["id"], tenant_id=ctx.tenant_id)
    return {"success": ok, "id": args["id"]}


# ── requires_human floor (opt-in, v2.requires_human_tags) ──
#
# Agents parked their own work on the operator by filing tasks with
# requiresHuman=true — a red build, "file the fix as a PR", "optimize agent X".
# An instance that wants only money-moving or signature work to wait on a
# person lists those tags in the agent's manifest; these two tools then refuse
# the flag on any other task, with an error the model can act on. Enforced
# here because create_task/update_task are the boundary every engine agent
# crosses. The MCP server (robothor.api.mcp) carries no authenticated agent
# identity — createdByAgent is self-declared — so it stays unrestricted.


def requires_human_tags(agent_id: str) -> tuple[str, ...]:
    """The agent's ``v2.requires_human_tags``, or ``()`` when unrestricted.

    A seam: the suite replaces it so handlers run without a manifest directory.
    Read from the merged manifest (fleet ``_defaults.yaml`` included), so an
    instance can enable the floor fleet-wide in one place. An unreadable or
    missing manifest is treated as the default — no restriction — because the
    floor is opt-in and absence of evidence is not an opt-in.
    """
    if not agent_id:
        return ()
    try:
        from robothor.engine.config import EngineConfig, load_agent_config

        cfg = load_agent_config(agent_id, EngineConfig.from_env().manifest_dir)
    except Exception as exc:  # noqa: BLE001 - an unreadable manifest is "not opted in"
        logger.warning("requires_human_tags: manifest for %s unreadable: %s", agent_id, exc)
        return ()
    if cfg is None:
        return ()
    return tuple(cfg.requires_human_tags)


def _task_tags(raw: Any) -> set[str]:
    """A task's tags as a lower-cased set. Tolerates a comma-separated string."""
    if raw is None:
        return set()
    items = raw.split(",") if isinstance(raw, str) else raw if isinstance(raw, list | tuple) else []
    return {str(t).strip().lower() for t in items if str(t).strip()}


def _requires_human_error(allowed: tuple[str, ...]) -> dict[str, Any]:
    reserved = ", ".join(allowed)
    return {
        "error": (
            f"requires_human is reserved for tasks tagged {reserved} (money or signature). "
            "This is yours to do: do it, or assign it to an agent that can."
        ),
        "guard": "requires_human_tags",
        "retryable": False,
    }


def requires_human_denial(ctx: ToolContext, tags: Any) -> dict[str, Any] | None:
    """``None`` when this agent may set requires_human on a task with ``tags``."""
    allowed = requires_human_tags(ctx.agent_id)
    if not allowed:
        return None
    if _task_tags(tags) & {a.lower() for a in allowed}:
        return None
    return _requires_human_error(allowed)


# ── Tasks ──


@_handler("create_task")
async def _create_task(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    import re as _re

    from robothor.crm.dal import create_task, find_task_by_dedup_key
    from robothor.engine.runtime.task_recovery import task_options

    if args.get("requiresHuman"):
        denial = requires_human_denial(ctx, args.get("tags"))
        if denial is not None:
            return denial

    follow_up_at, follow_up_error = parse_follow_up_at(args.get("followUpAt"))
    if follow_up_error:
        return {"error": follow_up_error}

    # Server-side dedup: check for existing task with any known dedup key
    body_text = args.get("body") or ""
    dedup_keys = ["threadId", "conversationId", "eventId", "escalationId"]
    for key in dedup_keys:
        match = _re.search(rf"{key}:\s*(\S+)", body_text)
        if match:
            existing = await asyncio.to_thread(
                find_task_by_dedup_key,
                key_name=key,
                key_value=match.group(1),
                include_recently_resolved=True,
                tenant_id=ctx.tenant_id,
            )
            if existing:
                from robothor.engine.runtime.task_receipts import remember_existing

                await asyncio.to_thread(remember_existing, ctx.tenant_id, existing["id"])
                return {
                    "id": existing["id"],
                    "title": existing["title"],
                    "deduplicated": True,
                }
            break  # Only check the first matching key

    # Author attribution precedence: explicit arg > context override > agent_id.
    # The context override lets the scout beat (running as agent_id='main')
    # file tasks attributed to 'scout' for CRM timeline clarity.
    author = args.get("createdByAgent") or ctx.task_author_override or ctx.agent_id
    try:
        options = task_options(ctx, args)
    except EffectIdentityError as exc:
        return exc.refusal()
    task_id = await asyncio.to_thread(
        create_task,
        title=args.get("title", ""),
        body=args.get("body"),
        status=args.get("status", "TODO"),
        due_at=args.get("dueAt"),
        person_id=args.get("personId"),
        company_id=args.get("companyId"),
        assigned_to_agent=args.get("assignedToAgent"),
        created_by_agent=author,
        priority=args.get("priority", "normal"),
        tags=args.get("tags"),
        parent_task_id=args.get("parentTaskId"),
        requires_human=args.get("requiresHuman", False),
        follow_up_at=follow_up_at,
        tenant_id=ctx.tenant_id,
        **options,
    )
    if isinstance(task_id, dict):
        return task_id
    if not task_id:
        return {"error": "Failed to create task", "outcome_unknown": True, "retryable": False}
    result: dict[str, Any] = {"id": task_id, "title": args.get("title", "")}
    if follow_up_at is not None:
        result["followUpAt"] = follow_up_at.isoformat()
    return result


# ── Escalation (the manifest's escalates_to, at runtime) ──


def escalation_target(agent_id: str) -> str:
    """The agent's ``escalates_to``, or ``""`` when its manifest names none.

    A seam, like ``requires_human_tags``: read from the merged manifest (fleet
    ``_defaults.yaml`` included), so the suite can replace it.
    """
    if not agent_id:
        return ""
    from robothor.engine.config import EngineConfig, load_agent_config

    cfg = load_agent_config(agent_id, EngineConfig.from_env().manifest_dir)
    return (cfg.escalates_to or "") if cfg is not None else ""


def _escalation_body(summary: str, case: dict[str, Any], agent_id: str) -> str:
    import json as _json

    case_json = _json.dumps(case, indent=2, ensure_ascii=False, default=str)
    return f"Escalated by {agent_id}.\n\n{summary}\n\nCase:\n```json\n{case_json}\n```"


@_handler("escalate_case")
async def _escalate_case(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Hand a case to this agent's ``escalates_to`` agent as a task assigned to it.

    The task carries the case in its body and the tags ``escalation`` and
    ``case:<key>``; its ``task.assigned`` event starts the target through its
    hook. With a ``caseKey``, while this agent has an open escalation for that
    case a repeat returns it (``created: false``) instead of a second task;
    without one every call is a new case.
    """
    from robothor.crm.dal import create_task, list_tasks

    summary = str(args.get("summary") or "").strip()
    case = args.get("case")
    if not summary:
        return {"error": "escalate_case needs a summary", "retryable": False}
    if not isinstance(case, dict):
        return {"error": "escalate_case needs case as an object", "retryable": False}
    target = await asyncio.to_thread(escalation_target, ctx.agent_id)
    if not target:
        return {
            "error": (
                f"Agent {ctx.agent_id or '(none)'} has no escalates_to in its manifest, "
                "so there is no one to escalate to. Nothing was created."
            ),
            "retryable": False,
        }
    key = str(args.get("caseKey") or "").strip()
    if ":" in target:
        from robothor.engine.tools.handlers import a2a as a2a_handlers

        delegate_args: dict[str, Any] = {
            "target": target,
            "message": "",
            "skill": "escalate",
            "data": {
                "summary": summary,
                "case": case,
                "tags": [str(t) for t in (args.get("tags") or [])],
                "caseKey": key or None,
                "personId": args.get("personId"),
                "companyId": args.get("companyId"),
            },
        }
        raw_cls = str(args.get("data_classification") or "").strip().lower()
        if raw_cls:
            delegate_args["data_classification"] = raw_cls

        terminal_states = {
            "TASK_STATE_COMPLETED",
            "TASK_STATE_FAILED",
            "TASK_STATE_CANCELED",
            "TASK_STATE_REJECTED",
        }
        if key:
            idem_key = f"escalate:{ctx.agent_id}:{key}"
            res: dict[str, Any] = {}
            for _ in range(16):
                res = await a2a_handlers._handle_a2a_delegate(
                    {**delegate_args, "idempotency_key": idem_key},
                    ctx,
                )
                if "error" in res:
                    return res
                if res.get("created", True):
                    break
                existing_task = res.get("task") or {}
                existing_state = str((existing_task.get("status") or {}).get("state") or "")
                closed_id = str(existing_task.get("id") or "").strip()
                if existing_state in terminal_states and closed_id:
                    idem_key = f"escalate:{ctx.agent_id}:{key}:{closed_id}"
                    continue
                break
        else:
            res = await a2a_handlers._handle_a2a_delegate(delegate_args, ctx)
            if "error" in res:
                return res
        task = res.get("task") or {}
        return {
            "id": task.get("id"),
            "assigned_to_agent": target,
            "created": bool(res.get("created", True)),
            "a2a_task": task,
        }
    if key:
        # This agent's open escalation of the same case, a snoozed one waiting
        # on a follow-up included: a repeat returns it, not a second task.
        open_tasks = await asyncio.to_thread(
            list_tasks,
            tags=["escalation", f"case:{key}"],
            created_by_agent=ctx.agent_id,
            include_snoozed=True,
            limit=1,
            tenant_id=ctx.tenant_id,
        )
        if open_tasks:
            return {
                "id": open_tasks[0]["id"],
                "assigned_to_agent": open_tasks[0].get("assignedToAgent"),
                "created": False,
            }
    tags = ["escalation"] + [str(t) for t in (args.get("tags") or []) if str(t) != "escalation"]
    if key:
        tags.append(f"case:{key}")
    task_id = await asyncio.to_thread(
        create_task,
        title=f"Escalation: {summary[:120]}",
        body=_escalation_body(summary, case, ctx.agent_id),
        person_id=args.get("personId"),
        company_id=args.get("companyId"),
        # The calling agent, as the repeat check looks it up.
        created_by_agent=ctx.agent_id,
        assigned_to_agent=target,
        tags=tags,
        tenant_id=ctx.tenant_id,
    )
    if isinstance(task_id, dict):
        return task_id
    if not task_id:
        return {"error": "Failed to create the escalation task", "retryable": False}
    return {"id": task_id, "assigned_to_agent": target, "created": True}


@_handler("get_task")
async def _get_task(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import get_task
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_scope,
        scope_for_query,
    )

    # The id shape is validated in _handler, for every id-bearing tool in
    # this module (see robothor.crm.tool_ids) — this one used to carry the only
    # copy of that guard.
    _mode = data_scoping_mode()
    result = await asyncio.to_thread(
        get_task,
        args["id"],
        tenant_id=ctx.tenant_id,
        scope=scope_for_query(_mode, ctx.identity),
    )

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        _dropped = rows_dropped_by_scope([result] if result else [], _obs_scope)
        log_would_drop(
            tool_name="get_task",
            user_id=ctx.user_id,
            scope=_obs_scope,
            dropped=_dropped,
            table="crm_tasks",
        )

    return result or {"error": "Task not found"}


@_handler("list_tasks")
async def _list_tasks(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import list_tasks
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_scope,
        scope_for_query,
    )

    _mode = data_scoping_mode()
    results = await asyncio.to_thread(
        list_tasks,
        status=args.get("status"),
        person_id=args.get("personId"),
        assigned_to_agent=args.get("assignedToAgent"),
        created_by_agent=args.get("createdByAgent"),
        priority=args.get("priority"),
        tags=args.get("tags"),
        exclude_resolved=args.get("excludeResolved", True),
        requires_human=args.get("requiresHuman"),
        limit=args.get("limit", 50),
        tenant_id=ctx.tenant_id,
        scope=scope_for_query(_mode, ctx.identity),
        overdue=bool(args.get("overdue", False)),
        unowned=bool(args.get("unowned", False)),
    )

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        _dropped = rows_dropped_by_scope(results, _obs_scope)
        log_would_drop(
            tool_name="list_tasks",
            user_id=ctx.user_id,
            scope=_obs_scope,
            dropped=_dropped,
            table="crm_tasks",
        )

    return {"tasks": results, "count": len(results)}


@_handler("update_task")
async def _update_task(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import update_task

    tid = args.get("id", "")
    field_map = {
        "title": "title",
        "body": "body",
        "status": "status",
        "dueAt": "due_at",
        "personId": "person_id",
        "companyId": "company_id",
        "assignedToAgent": "assigned_to_agent",
        "priority": "priority",
        "tags": "tags",
        "addTags": "add_tags",
        "removeTags": "remove_tags",
        "resolution": "resolution",
        "requiresHuman": "requires_human",
    }
    from robothor.crm.task_tags import task_tag_args_error, task_update_result

    kwargs = {dal_key: args[k] for k, dal_key in field_map.items() if k in args and k != "id"}
    bad = task_tag_args_error(args)
    if bad is not None:
        return bad
    if "followUpAt" in args:
        follow_up_at, follow_up_error = parse_follow_up_at(args["followUpAt"])
        if follow_up_error:
            return {"error": follow_up_error}
        kwargs["follow_up_at"] = follow_up_at  # None clears it
    if kwargs.get("requires_human") and requires_human_tags(ctx.agent_id):
        denial = await _requires_human_update_denial(ctx, tid, kwargs)
        if denial is not None:
            return denial
    # Author attribution for task history: context override > agent_id.
    changed_by = ctx.task_author_override or ctx.agent_id
    ok = await asyncio.to_thread(
        update_task, tid, changed_by=changed_by, tenant_id=ctx.tenant_id, **kwargs
    )
    result = task_update_result(tid, ok)
    # Echo the stored time only when the update went through.
    if "follow_up_at" in kwargs and update_succeeded(ok):
        when = kwargs["follow_up_at"]
        result["followUpAt"] = when.isoformat() if when is not None else None
    return result


async def _requires_human_update_denial(
    ctx: ToolContext, tid: str, kwargs: dict[str, Any]
) -> dict[str, Any] | None:
    """Flipping an existing task onto a person: judge the tags it will carry after this call."""
    from robothor.crm.dal import get_task
    from robothor.crm.task_tags import apply_tag_edit

    current = await asyncio.to_thread(get_task, tid, tenant_id=ctx.tenant_id)
    tags = apply_tag_edit(
        (current or {}).get("tags"),
        tags=kwargs.get("tags"),
        add=kwargs.get("add_tags"),
        remove=kwargs.get("remove_tags"),
    ).tags
    return requires_human_denial(ctx, tags)


@_handler("delete_task")
async def _delete_task(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import delete_task

    ok = await asyncio.to_thread(delete_task, args["id"], tenant_id=ctx.tenant_id)
    return {"success": ok, "id": args["id"]}


@_handler("resolve_task")
async def _resolve_task(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import resolve_task

    task_id = args["id"]
    resolve_result = await asyncio.to_thread(
        resolve_task,
        task_id=task_id,
        resolution=args.get("resolution", ""),
        agent_id=ctx.agent_id,
        tenant_id=ctx.tenant_id,
    )
    return {"success": resolve_result, "id": task_id}


@_handler("list_agent_tasks")
async def _list_agent_tasks(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import list_agent_tasks
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_scope,
        scope_for_query,
    )

    _mode = data_scoping_mode()
    results = await asyncio.to_thread(
        list_agent_tasks,
        agent_id=args.get("agentId", ctx.agent_id),
        include_unassigned=args.get("includeUnassigned", False),
        status=args.get("status"),
        exclude_resolved=args.get("excludeResolved", True),
        limit=args.get("limit", 50),
        tenant_id=ctx.tenant_id,
        scope=scope_for_query(_mode, ctx.identity),
    )

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        _dropped = rows_dropped_by_scope(results, _obs_scope)
        log_would_drop(
            tool_name="list_agent_tasks",
            user_id=ctx.user_id,
            scope=_obs_scope,
            dropped=_dropped,
            table="crm_tasks",
        )

    return {"tasks": results, "count": len(results)}


@_handler("list_my_tasks")
async def _list_my_tasks(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import list_agent_tasks
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_scope,
        scope_for_query,
    )

    _mode = data_scoping_mode()
    results = await asyncio.to_thread(
        list_agent_tasks,
        agent_id=ctx.agent_id,
        include_unassigned=False,
        status=args.get("status"),
        exclude_resolved=args.get("excludeResolved", True),
        limit=args.get("limit", 50),
        tenant_id=ctx.tenant_id,
        scope=scope_for_query(_mode, ctx.identity),
    )

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        _dropped = rows_dropped_by_scope(results, _obs_scope)
        log_would_drop(
            tool_name="list_my_tasks",
            user_id=ctx.user_id,
            scope=_obs_scope,
            dropped=_dropped,
            table="crm_tasks",
        )

    return {"tasks": results, "count": len(results)}


# ── Task Summary Dashboard ──


@_handler("list_tasks_summary")
async def _list_tasks_summary(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Dashboard: counts by status, requires_human, by-agent, SLA overdue."""
    from psycopg2.extras import RealDictCursor

    from robothor.db.connection import get_connection

    def _query() -> dict[str, Any]:
        with get_connection() as conn:
            cur = conn.cursor(cursor_factory=RealDictCursor)
            # Status counts
            cur.execute(
                """SELECT status, COUNT(*) as count FROM crm_tasks
                   WHERE deleted_at IS NULL AND tenant_id = %s
                   GROUP BY status ORDER BY status""",
                (ctx.tenant_id,),
            )
            by_status = {r["status"]: r["count"] for r in cur.fetchall()}

            # Requires human count
            cur.execute(
                """SELECT COUNT(*) as count FROM crm_tasks
                   WHERE requires_human = TRUE AND resolved_at IS NULL
                     AND deleted_at IS NULL AND tenant_id = %s""",
                (ctx.tenant_id,),
            )
            requires_human = cur.fetchone()["count"]

            # By agent breakdown (top 15)
            cur.execute(
                """SELECT COALESCE(assigned_to_agent, 'unassigned') as agent,
                          status, COUNT(*) as count
                   FROM crm_tasks
                   WHERE deleted_at IS NULL AND resolved_at IS NULL AND tenant_id = %s
                   GROUP BY assigned_to_agent, status
                   ORDER BY count DESC LIMIT 30""",
                (ctx.tenant_id,),
            )
            by_agent_rows = cur.fetchall()
            by_agent: dict[str, dict[str, int]] = {}
            for r in by_agent_rows:
                agent = r["agent"]
                if agent not in by_agent:
                    by_agent[agent] = {}
                by_agent[agent][r["status"]] = r["count"]

            # SLA overdue count
            cur.execute(
                """SELECT COUNT(*) as count FROM crm_tasks
                   WHERE sla_deadline_at IS NOT NULL AND sla_deadline_at < NOW()
                     AND resolved_at IS NULL AND deleted_at IS NULL AND tenant_id = %s""",
                (ctx.tenant_id,),
            )
            sla_overdue = cur.fetchone()["count"]

            # Recent auto-task failures (tagged "failed")
            cur.execute(
                """SELECT COUNT(*) as count FROM crm_tasks
                   WHERE 'failed' = ANY(tags) AND resolved_at IS NULL
                     AND deleted_at IS NULL AND tenant_id = %s""",
                (ctx.tenant_id,),
            )
            failed_tasks = cur.fetchone()["count"]

            return {
                "by_status": by_status,
                "requires_human": requires_human,
                "by_agent": by_agent,
                "sla_overdue": sla_overdue,
                "failed_auto_tasks": failed_tasks,
            }

    return await asyncio.to_thread(_query)


# ── Task Review Workflow ──


@_handler("approve_task")
async def _approve_task(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import approve_task

    approve_result = await asyncio.to_thread(
        approve_task,
        task_id=args["id"],
        resolution=args.get("resolution", "Approved"),
        reviewer=ctx.agent_id or "engine",
        tenant_id=ctx.tenant_id,
    )
    if isinstance(approve_result, dict) and "error" in approve_result:
        return approve_result
    return {"success": True, "id": args["id"]}


@_handler("reject_task")
async def _reject_task(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import reject_task

    reject_result = await asyncio.to_thread(
        reject_task,
        task_id=args["id"],
        reason=args.get("reason", ""),
        reviewer=ctx.agent_id or "engine",
        change_requests=args.get("changeRequests"),
        tenant_id=ctx.tenant_id,
    )
    if isinstance(reject_result, dict) and "error" in reject_result:
        return reject_result
    return {"success": True, "id": args["id"]}


# ── Notifications ──


@_handler("send_notification")
async def _send_notification(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import send_notification

    from_agent = args.get("fromAgent", ctx.agent_id)
    to_agent = args.get("toAgent", "")
    notification_type = args.get("notificationType", "")

    nid = await asyncio.to_thread(
        send_notification,
        from_agent=from_agent,
        to_agent=to_agent,
        notification_type=notification_type,
        subject=args.get("subject", ""),
        body=args.get("body"),
        metadata=args.get("metadata"),
        task_id=args.get("taskId"),
        tenant_id=ctx.tenant_id,
    )
    if nid:
        try:
            from robothor.events.bus import publish

            await asyncio.to_thread(
                publish,
                "agent",
                "notification.sent",
                {
                    "notification_id": nid,
                    "from_agent": from_agent,
                    "to_agent": to_agent,
                    "type": notification_type,
                    "tenant_id": ctx.tenant_id,
                },
                source="engine",
                tenant_id=ctx.tenant_id,
            )
        except Exception as e:
            logger.debug("Best-effort notification.sent event publish failed: %s", e)
        return {"id": nid, "subject": args.get("subject", "")}
    return {"error": "Failed to send notification"}


@_handler("get_inbox")
async def _get_inbox(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import get_agent_inbox

    results = await asyncio.to_thread(
        get_agent_inbox,
        agent_id=args.get("agentId", ctx.agent_id),
        unread_only=args.get("unreadOnly", True),
        type_filter=args.get("typeFilter"),
        limit=args.get("limit", 50),
        tenant_id=ctx.tenant_id,
    )
    return {"notifications": results, "count": len(results)}


@_handler("ack_notification")
async def _ack_notification(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import acknowledge_notification

    ok = await asyncio.to_thread(
        acknowledge_notification, args.get("notificationId", ""), tenant_id=ctx.tenant_id
    )
    return {"success": ok, "id": args.get("notificationId", "")}


# ── Metadata ──


@_handler("get_metadata_objects")
async def _get_metadata_objects(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import get_metadata_objects

    return {"objects": await asyncio.to_thread(get_metadata_objects)}


@_handler("get_object_metadata")
async def _get_object_metadata(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import get_object_metadata

    return await asyncio.to_thread(get_object_metadata, args.get("objectName", "")) or {
        "error": "Object not found"
    }


@_handler("search_records")
async def _search_records(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import search_answer, search_records
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_identity_scope,
        rows_dropped_by_scope,
        scope_for_query,
    )

    _mode = data_scoping_mode()
    try:
        results = await asyncio.to_thread(
            search_records,
            query=args.get("query", ""),
            object_name=args.get("objectName"),
            limit=args.get("limit", 20),
            tenant_id=ctx.tenant_id,
            scope=scope_for_query(_mode, ctx.identity),
        )
    except ValueError as exc:
        return {"error": str(exc)}

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        # search_records fans out across sub-tables with different
        # ownership shapes (crm_people is own-row-only via id; crm_notes/
        # crm_tasks are own+shared via person_id; crm_companies is
        # deliberately unscoped — see robothor.crm.dal.search_records
        # docstring) — count would-drop per table, not globally.
        by_table: dict[str, list[dict[str, Any]]] = {}
        for r in results:
            by_table.setdefault(r.get("_table", ""), []).append(r)
        for table, rows in by_table.items():
            if table == "crm_people":
                _dropped = rows_dropped_by_identity_scope(rows, _obs_scope)
            elif table in ("crm_notes", "crm_tasks"):
                _dropped = rows_dropped_by_scope(rows, _obs_scope)
            else:
                _dropped = 0  # crm_companies: unscoped by design
            log_would_drop(
                tool_name="search_records",
                user_id=ctx.user_id,
                scope=_obs_scope,
                dropped=_dropped,
                table=table,
            )

    return search_answer(
        results, args.get("query", ""), args.get("objectName"), args.get("limit", 20)
    )


# ── Conversations ──


@_handler("list_conversations")
async def _list_conversations(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import list_conversations
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_scope,
        scope_for_query,
    )

    _mode = data_scoping_mode()
    convos = await asyncio.to_thread(
        list_conversations,
        status=args.get("status", "open"),
        page=args.get("page", 1),
        tenant_id=ctx.tenant_id,
        scope=scope_for_query(_mode, ctx.identity),
    )

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        _dropped = rows_dropped_by_scope(convos, _obs_scope)
        log_would_drop(
            tool_name="list_conversations",
            user_id=ctx.user_id,
            scope=_obs_scope,
            dropped=_dropped,
            table="crm_conversations",
        )

    return {"conversations": convos, "count": len(convos)}


@_handler("get_conversation")
async def _get_conversation(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import get_conversation
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_scope,
        scope_for_query,
    )

    _mode = data_scoping_mode()
    result = await asyncio.to_thread(
        get_conversation,
        args["conversationId"],
        tenant_id=ctx.tenant_id,
        scope=scope_for_query(_mode, ctx.identity),
    )

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        _dropped = rows_dropped_by_scope([result] if result else [], _obs_scope)
        log_would_drop(
            tool_name="get_conversation",
            user_id=ctx.user_id,
            scope=_obs_scope,
            dropped=_dropped,
            table="crm_conversations",
        )

    return result or {"error": "Conversation not found"}


@_handler("list_messages")
async def _list_messages(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import list_messages
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import log_would_drop, observe_scope, scope_for_query

    # _handler has already refused a non-integer conversation id (see
    # id_argument_error); this is the coercion the DAL needs, not a second
    # check. Kept defensive so a direct call cannot reach SQL with a string.
    try:
        conversation_id = int(str(args.get("conversationId")))
    except (TypeError, ValueError):
        return id_argument_error("list_messages", args) or {
            "error": "conversationId is not a valid id — expected an integer id"
        }

    _mode = data_scoping_mode()
    result = await asyncio.to_thread(
        list_messages,
        conversation_id,
        tenant_id=ctx.tenant_id,
        scope=scope_for_query(_mode, ctx.identity),
    )
    if isinstance(result, dict) and "error" in result:
        return result

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        # list_messages is all-or-nothing (own conversation or refused, no
        # per-row filtering) — dry-run the same ownership check enforce
        # mode would apply and log the would-be refusal, without denying.
        from robothor.crm.dal import get_conversation

        convo = await asyncio.to_thread(get_conversation, conversation_id, tenant_id=ctx.tenant_id)
        convo_person = (convo or {}).get("person_id") if convo else None
        if convo_person not in (None, _obs_scope.person_id):
            log_would_drop(
                tool_name="list_messages",
                user_id=ctx.user_id,
                scope=_obs_scope,
                dropped=len(result) if isinstance(result, list) else 0,
                table="crm_messages",
            )

    return {"payload": result}


@_handler("create_message")
async def _create_message(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import send_message
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import scope_for_query

    msg_result = await asyncio.to_thread(
        send_message,
        conversation_id=args["conversationId"],
        content=args.get("content", ""),
        message_type=args.get("messageType", "outgoing"),
        private=args.get("private", False),
        sender_type=args.get("senderType"),
        sender_name=args.get("senderName"),
        external_id=args.get("externalId"),
        # The list_messages ownership rule: a restricted session writes (and
        # reads back by outside id) only conversations it may see.
        scope=scope_for_query(data_scoping_mode(), ctx.identity),
        tenant_id=ctx.tenant_id,
    )
    if not msg_result:
        return {
            "error": "Failed to create message — the conversation is not one this session "
            "can see, or the write failed; use list_conversations to find a conversation id"
        }
    # The row carries datetimes; the engine stores the result as JSON.
    return cast("dict[str, Any]", json_safe(dict(msg_result)))


@_handler("create_conversation")
async def _create_conversation(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Open a conversation keyed by an outside system's id (idempotent)."""
    from robothor.crm.dal import open_conversation_by_reference
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import scope_for_query

    person_id = _canonical_uuid((args.get("personId") or "").strip()) or None
    company_id = (args.get("companyId") or "").strip() or None
    # A conversation with no person, or another person's, is readable by
    # sessions this one should not reach: a restricted caller in enforce mode
    # opens conversations only for its own person.
    scope = scope_for_query(data_scoping_mode(), ctx.identity)
    if scope is not None and (person_id is None or person_id != scope.person_id):
        return {"error": "this session may open conversations only for its own person"}
    try:
        opened = await asyncio.to_thread(
            open_conversation_by_reference,
            args.get("externalSystem") or "",
            args.get("externalId") or "",
            subject=args.get("subject") or "",
            person_id=person_id,
            company_id=company_id,
            channel=(args.get("channel") or "").strip() or "agent",
            scope=scope,
            tenant_id=ctx.tenant_id,
        )
    except ValueError as exc:
        return {"error": str(exc)}
    # The engine stores the result as JSON: no datetimes.
    return cast("dict[str, Any]", json_safe(opened))


@_handler("toggle_conversation_status")
async def _toggle_conversation_status(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import toggle_conversation_status

    ok = await asyncio.to_thread(
        toggle_conversation_status,
        conversation_id=args["conversationId"],
        status=args.get("status", "resolved"),
        tenant_id=ctx.tenant_id,
    )
    return {"success": ok, "conversationId": args["conversationId"]}


# ── Merge ──


@_handler("merge_people")
async def _merge_people(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import merge_people as _merge_people

    merge_result = await asyncio.to_thread(
        _merge_people,
        keeper_id=args.get("keeperId", ""),
        loser_id=args.get("loserId", ""),
        tenant_id=ctx.tenant_id,
    )
    if merge_result:
        return {"success": True, "keeper": merge_result}
    return {"error": "Merge failed — one or both IDs not found"}


@_handler("merge_contacts")
async def _merge_contacts(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    # Alias for merge_people
    return cast("dict[str, Any]", await _merge_people(args, ctx))


@_handler("merge_companies")
async def _merge_companies(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import merge_companies as _merge_companies_dal

    company_merge = await asyncio.to_thread(
        _merge_companies_dal,
        keeper_id=args.get("keeperId", ""),
        loser_id=args.get("loserId", ""),
        tenant_id=ctx.tenant_id,
    )
    if company_merge:
        return {"success": True, "keeper": company_merge}
    return {"error": "Merge failed — one or both IDs not found"}


# ── Company hierarchy, outside ids, affiliations ─────────────────────────
#
# The DAL refuses bad input with ValueError (a person or company not in this
# tenant, a blank role); that comes back as a recoverable {"error": ...}.


def _scope_people_rows(
    rows: list[dict[str, Any]], ctx: ToolContext, *, tool_name: str, id_key: str
) -> list[dict[str, Any]]:
    """Apply identity data scoping to rows that each name one person.

    The same rule as ``get_person`` and ``get_contact_360``: under
    ``ROBOTHOR_DATA_SCOPING=enforce`` a restricted caller (any role outside
    owner/admin/service) keeps only rows about its own person; in observe
    mode nothing is filtered and the would-be drop is logged. Companies are
    not scoped, only the people attached to them.
    """
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_identity_scope,
        scope_for_query,
    )

    mode = data_scoping_mode()
    obs = observe_scope(mode, ctx.identity)
    if obs:
        log_would_drop(
            tool_name=tool_name,
            user_id=ctx.user_id,
            scope=obs,
            dropped=rows_dropped_by_identity_scope(rows, obs, id_key=id_key),
            table="crm_people",
        )
    scope = scope_for_query(mode, ctx.identity)
    if scope is None:
        return rows
    return [r for r in rows if r.get(id_key) == scope.person_id]


def _canonical_uuid(value: str) -> str:
    """``value`` in the canonical UUID form when it parses as one, else as given.

    The id guard accepts braced and hyphen-less spellings; the scope check
    compares against the identity's canonical id, so they are compared as one."""
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return value


@_handler("set_affiliation")
async def _set_affiliation(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import set_affiliation

    person_id = _canonical_uuid((args.get("personId") or "").strip())
    company_id = (args.get("companyId") or "").strip()
    role = (args.get("role") or "").strip()
    if not role:
        return {"error": "role is required"}
    attributes = args.get("attributes")
    if attributes is not None and not isinstance(attributes, dict):
        return {"error": "attributes must be an object"}
    # The write returns the person's row, so it follows the read rule: a
    # restricted caller in enforce mode may set only its own person's roles.
    if not _scope_people_rows(
        [{"personId": person_id}], ctx, tool_name="set_affiliation", id_key="personId"
    ):
        return {"error": "this session may set affiliations only for its own person"}
    try:
        return cast(
            "dict[str, Any]",
            await asyncio.to_thread(
                set_affiliation,
                person_id,
                company_id,
                role,
                attributes=attributes,
                is_active=bool(args.get("isActive", True)),
                tenant_id=ctx.tenant_id,
            ),
        )
    except ValueError as exc:
        return {"error": str(exc)}


@_handler("list_affiliations")
async def _list_affiliations(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import list_affiliations_page
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import scope_for_query

    person_id = _canonical_uuid((args.get("personId") or "").strip()) or None
    company_id = (args.get("companyId") or "").strip() or None
    if person_id is None and company_id is None:
        return {"error": "personId or companyId is required"}
    role = (args.get("role") or "").strip() or None
    limit = max(1, min(int(args.get("limit") or 200), 500))
    offset = max(0, int(args.get("offset") or 0))
    scope = scope_for_query(data_scoping_mode(), ctx.identity)
    if scope is not None:
        # A restricted caller pages through its own person's rows only, so the
        # total it is told counts nobody else.
        if scope.person_id is None or (person_id is not None and person_id != scope.person_id):
            empty: dict[str, Any] = {"affiliations": [], "count": 0, "total": 0}
            return {**empty, "offset": offset, "limit": limit, "hasMore": False}
        person_id = scope.person_id
    page = await asyncio.to_thread(
        list_affiliations_page,
        person_id=person_id,
        company_id=company_id,
        role=role,
        active_only=bool(args.get("activeOnly", True)),
        limit=limit,
        offset=offset,
        tenant_id=ctx.tenant_id,
    )
    rows = _scope_people_rows(
        page["affiliations"], ctx, tool_name="list_affiliations", id_key="personId"
    )
    return {
        "affiliations": rows,
        "count": len(rows),
        "total": page["total"],
        "offset": page["offset"],
        "limit": page["limit"],
        "hasMore": page["hasMore"],
    }


@_handler("list_company_children")
async def _list_company_children(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import list_company_children

    company_id = (args.get("companyId") or "").strip()
    children = await asyncio.to_thread(list_company_children, company_id, tenant_id=ctx.tenant_id)
    return {"companyId": company_id, "children": children, "count": len(children)}


async def _find_by_identifier(
    args: dict[str, Any], ctx: ToolContext, lookup: Callable[..., Any], key: str
) -> dict[str, Any]:
    system = (args.get("system") or "").strip()
    identifier = (args.get("identifier") or "").strip()
    if not system or not identifier:
        return {"error": "system and identifier are required"}
    found = await asyncio.to_thread(lookup, system, identifier, tenant_id=ctx.tenant_id)
    return {"found": found is not None, key: found}


@_handler("find_company_by_identifier")
async def _find_company_by_identifier(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import get_company_by_identifier

    return await _find_by_identifier(args, ctx, get_company_by_identifier, "company")


@_handler("find_person_by_identifier")
async def _find_person_by_identifier(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import get_person_by_identifier

    result = await _find_by_identifier(args, ctx, get_person_by_identifier, "person")
    person = result.get("person")
    if person and not _scope_people_rows(
        [person], ctx, tool_name="find_person_by_identifier", id_key="id"
    ):
        # Someone else's record: answered exactly like "nothing maps to it",
        # so a restricted caller cannot even learn that the id exists.
        return {"found": False, "person": None}
    return result


async def _resolve_by_identifier(
    args: dict[str, Any], ctx: ToolContext, resolve: Callable[..., Any], **display: Any
) -> dict[str, Any]:
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import scope_for_query

    system = (args.get("system") or "").strip()
    identifier = (args.get("identifier") or "").strip()
    if not system or not identifier:
        return {"error": "system and identifier are required"}
    # A restricted session neither creates contacts nor learns whom an outside
    # id maps to (find_person_by_identifier answers it "not found").
    if scope_for_query(data_scoping_mode(), ctx.identity) is not None:
        return {"error": "this session may not resolve contacts by outside id"}
    try:
        resolved = await asyncio.to_thread(
            resolve, system, identifier, **display, tenant_id=ctx.tenant_id
        )
    except ValueError as exc:
        return {"error": str(exc)}
    # The engine stores the result as JSON: no datetimes.
    return cast("dict[str, Any]", json_safe(resolved))


@_handler("resolve_person_by_identifier")
async def _resolve_person_by_identifier(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import resolve_person_by_identifier

    return await _resolve_by_identifier(
        args,
        ctx,
        resolve_person_by_identifier,
        first_name=args.get("firstName"),
        last_name=args.get("lastName"),
        email=args.get("email"),
        phone=args.get("phone"),
    )


@_handler("resolve_company_by_identifier")
async def _resolve_company_by_identifier(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.crm.dal import resolve_company_by_identifier

    return await _resolve_by_identifier(
        args,
        ctx,
        resolve_company_by_identifier,
        name=args.get("name"),
        domain_name=args.get("domainName"),
    )


# ── Contact 360 — agent-facing holistic lookup ───────────────────────────


@_handler("get_contact_360")
async def _get_contact_360(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Return the unified view of a contact: identity + counts + recent
    timeline + open tasks + recent notes + memory snippets.

    Args:
      id:              person_id UUID (preferred)
      companyId:       OR a company UUID — returns the company's structure instead
      identifier:      OR a channel identifier string (email, phone, telegram id)
      channel:         channel for identifier lookup — default 'email'
      timeline_limit:  how many timeline rows to include (default 50)
    """
    from robothor.crm.dal import (
        get_contact_360 as _dal_get_contact_360,
    )
    from robothor.crm.dal import (
        resolve_contact,
    )

    person_id = (args.get("id") or "").strip()
    company_id = (args.get("companyId") or "").strip()
    if not person_id and company_id:
        # A company's view: parent, chain, children, people by role, outside ids.
        from robothor.crm.dal import get_company_view
        from robothor.engine.feature_flags import data_scoping_mode
        from robothor.identity.scope import scope_for_query

        scope = scope_for_query(data_scoping_mode(), ctx.identity)
        # A restricted caller's own rows are asked for directly: at a company
        # with more people than one page holds, they could sort past it.
        narrow = {"person_id": scope.person_id} if scope is not None else {}
        view = await asyncio.to_thread(
            get_company_view, company_id, tenant_id=ctx.tenant_id, **narrow
        )
        if view is None:
            return {"error": f"company not found: {company_id}"}
        # The company is unscoped; the people attached to it are not.
        rows = view.get("affiliations") or []
        view["affiliations"] = _scope_people_rows(
            rows, ctx, tool_name="get_contact_360", id_key="personId"
        )
        if scope is not None:
            # Scoped: the total counts only the rows this caller may see.
            view["affiliationsTotal"] = len(view["affiliations"])
        return view
    if not person_id:
        identifier = (args.get("identifier") or "").strip()
        if not identifier:
            return {"error": "id or identifier is required"}
        channel = (args.get("channel") or "email").strip()
        mapping = await asyncio.to_thread(resolve_contact, channel, identifier, None, ctx.tenant_id)
        person_id = str(mapping.get("person_id") or "").strip()
        if not person_id:
            return {"error": f"no CRM person mapped to {channel}:{identifier}"}

    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_identity_scope,
        scope_for_query,
    )

    # get_contact_360 is a "give me everything about person X" call, not a
    # filtered listing — own-row-only, no org-general carve-out (see
    # robothor.crm.dal.get_contact_360): a restricted mismatch is a hard
    # denial in enforce, "the whole record" in observe/off.
    _mode = data_scoping_mode()
    timeline_limit = int(args.get("timeline_limit", 50))
    result = await asyncio.to_thread(
        _dal_get_contact_360,
        person_id,
        tenant_id=ctx.tenant_id,
        timeline_limit=timeline_limit,
        scope=scope_for_query(_mode, ctx.identity),
    )

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        _dropped = rows_dropped_by_identity_scope([{"id": person_id}], _obs_scope)
        log_would_drop(
            tool_name="get_contact_360",
            user_id=ctx.user_id,
            scope=_obs_scope,
            dropped=_dropped,
            table="crm_people",
        )

    return result


@_handler("list_contact_messages")
async def _list_contact_messages(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Fetch message bodies for a person, optionally filtered by channel."""
    from robothor.crm.dal import get_person_messages
    from robothor.engine.feature_flags import data_scoping_mode
    from robothor.identity.scope import (
        log_would_drop,
        observe_scope,
        rows_dropped_by_identity_scope,
        scope_for_query,
    )

    person_id = (args.get("id") or "").strip()
    if not person_id:
        return {"error": "id is required"}
    channel = args.get("channel")
    limit = int(args.get("limit", 100))

    # get_person_messages is a "give me this person's messages" call — a
    # person's messages are inherently person-linked, unlike list_messages's
    # conversation which can be unlinked. Own-row-only, no org-general
    # carve-out (see robothor.crm.dal.get_person_messages): a restricted
    # mismatch is a hard denial in enforce, the real messages in observe/off.
    _mode = data_scoping_mode()
    rows = await asyncio.to_thread(
        get_person_messages,
        person_id,
        channel=channel,
        limit=limit,
        tenant_id=ctx.tenant_id,
        scope=scope_for_query(_mode, ctx.identity),
    )

    _obs_scope = observe_scope(_mode, ctx.identity)
    if _obs_scope:
        _dropped = rows_dropped_by_identity_scope([{"id": person_id}], _obs_scope)
        log_would_drop(
            tool_name="list_contact_messages",
            user_id=ctx.user_id,
            scope=_obs_scope,
            dropped=_dropped,
            table="message",
        )

    if isinstance(rows, dict) and "error" in rows:
        return rows
    return {"messages": rows}
