"""Notes & Tasks routes."""

from __future__ import annotations

import re
from datetime import UTC

from deps import get_actor_id, get_tenant_id
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

# Keep these at runtime, NOT under TYPE_CHECKING — FastAPI must see the
# Pydantic models at runtime to bind them as request bodies. If moved into
# a TYPE_CHECKING block, FastAPI treats the body parameter as a query
# parameter and every POST/PATCH returns 422. (Caught by CI 2026-05-11.)
from models import (  # noqa: TC002
    AnswerQuestionRequest,
    ApproveTaskRequest,
    CreateNoteRequest,
    CreateTaskRequest,
    RejectTaskRequest,
    UpdateTaskRequest,
)

from robothor.crm.dal import (
    answer_question,
    approve_task,
    create_note,
    create_task,
    delete_note,
    delete_task,
    find_task_by_thread_id,
    get_note,
    get_task,
    get_task_history,
    list_agent_tasks,
    list_notes,
    list_tasks,
    reject_task,
    resolve_task,
    send_notification,
    update_task,
)
from robothor.events.bus import publish
from routers._operator import is_tenant_operator

router = APIRouter(prefix="/api", tags=["notes", "tasks"])


# ─── Notes ───────────────────────────────────────────────────────────────


@router.get("/notes")
def api_list_notes(
    personId: str | None = Query(None),
    companyId: str | None = Query(None),
    limit: int = Query(50),
    tenant_id: str = Depends(get_tenant_id),
):
    return {"notes": list_notes(personId, companyId, limit, tenant_id=tenant_id)}


@router.post("/notes")
def api_create_note(
    body: CreateNoteRequest,
    tenant_id: str = Depends(get_tenant_id),
):
    if not body.title:
        return JSONResponse({"error": "title required"}, status_code=400)
    note_id = create_note(body.title, body.body, body.personId, body.companyId, tenant_id=tenant_id)
    if note_id:
        return {"id": note_id, "title": body.title}
    return JSONResponse({"error": "failed to create note"}, status_code=500)


@router.get("/notes/{note_id}")
def api_get_note(
    note_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    result = get_note(note_id, tenant_id=tenant_id)
    if not result:
        return JSONResponse({"error": "note not found"}, status_code=404)
    return result


@router.delete("/notes/{note_id}")
def api_delete_note(
    note_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    if delete_note(note_id, tenant_id=tenant_id):
        return {"success": True, "id": note_id}
    return JSONResponse({"error": "note not found"}, status_code=404)


# ─── Tasks ───────────────────────────────────────────────────────────────


@router.get("/tasks")
def api_list_tasks(
    status: str | None = Query(None),
    personId: str | None = Query(None),
    assignedToAgent: str | None = Query(None),
    createdByAgent: str | None = Query(None),
    tags: str | None = Query(None),
    priority: str | None = Query(None),
    excludeResolved: bool = Query(False),
    limit: int = Query(50),
    tenant_id: str = Depends(get_tenant_id),
):
    tag_list = [t.strip() for t in tags.split(",")] if tags else None
    return {
        "tasks": list_tasks(
            status=status,
            person_id=personId,
            limit=limit,
            assigned_to_agent=assignedToAgent,
            created_by_agent=createdByAgent,
            tags=tag_list,
            priority=priority,
            exclude_resolved=excludeResolved,
            tenant_id=tenant_id,
        )
    }


@router.post("/tasks")
def api_create_task(
    body: CreateTaskRequest,
    actor_id: str | None = Depends(get_actor_id),
    tenant_id: str = Depends(get_tenant_id),
):
    if not body.title:
        return JSONResponse({"error": "title required"}, status_code=400)
    # Server-side dedup: check for existing task with same threadId
    if body.body and body.assignedToAgent:
        m = re.search(r"threadId:\s*([a-zA-Z0-9]+)", body.body)
        if m:
            existing = find_task_by_thread_id(
                m.group(1), assigned_to_agent=body.assignedToAgent, tenant_id=tenant_id
            )
            if existing:
                return {"id": existing["id"], "title": existing["title"], "deduplicated": True}
    # Auto-populate authorship from the verified service/user identity.
    agent_id = actor_id
    task_id = create_task(
        title=body.title,
        body=body.body,
        status=body.status,
        due_at=body.dueAt,
        person_id=body.personId,
        company_id=body.companyId,
        created_by_agent=agent_id,
        assigned_to_agent=body.assignedToAgent,
        priority=body.priority,
        tags=body.tags,
        parent_task_id=body.parentTaskId,
        objective=body.objective,
        next_action=body.nextAction,
        next_action_agent=body.nextActionAgent,
        blockers=body.blockers,
        question_for_operator=body.questionForOperator,
        autonomy_budget=body.autonomyBudget,
        tenant_id=tenant_id,
    )
    # Phase-1 contract: create_task returns {"error": reason} on validation
    # failure (e.g. malformed autonomy_budget). The dict is truthy, so a bare
    # `if task_id:` would publish a bogus task.created event with
    # task_id={"error":...} and return HTTP 200 with a corrupted body.
    # Mirror the PATCH handler's 422 guard before the success branch.
    if isinstance(task_id, dict) and "error" in task_id:
        return JSONResponse(task_id, status_code=422)
    if task_id:
        publish(
            "agent",
            "task.created",
            {
                "task_id": task_id,
                "title": body.title,
                "assigned_to_agent": body.assignedToAgent,
                "created_by_agent": agent_id,
                "priority": body.priority,
                "tags": body.tags or [],
                "tenant_id": tenant_id,
            },
            source="bridge",
            tenant_id=tenant_id,
        )
        # Auto-send task_assigned notification
        if body.assignedToAgent and agent_id:
            send_notification(
                from_agent=agent_id,
                to_agent=body.assignedToAgent,
                notification_type="task_assigned",
                subject=f"New task: {body.title}",
                body=body.body,
                task_id=task_id,
                tenant_id=tenant_id,
            )
        return {"id": task_id, "title": body.title}
    return JSONResponse({"error": "failed to create task"}, status_code=500)


@router.get("/tasks/agent/{agent_id}")
def api_list_agent_tasks(
    agent_id: str,
    status: str | None = Query(None),
    includeUnassigned: bool = Query(False),
    excludeResolved: bool = Query(False),
    limit: int = Query(50),
    tenant_id: str = Depends(get_tenant_id),
):
    return {
        "tasks": list_agent_tasks(
            agent_id=agent_id,
            include_unassigned=includeUnassigned,
            status=status,
            exclude_resolved=excludeResolved,
            limit=limit,
            tenant_id=tenant_id,
        )
    }


@router.get("/tasks/{task_id}")
def api_get_task(
    task_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    result = get_task(task_id, tenant_id=tenant_id)
    if not result:
        return JSONResponse({"error": "task not found"}, status_code=404)
    return result


@router.patch("/tasks/{task_id}")
def api_update_task(
    task_id: str,
    body: UpdateTaskRequest,
    actor_id: str | None = Depends(get_actor_id),
    tenant_id: str = Depends(get_tenant_id),
):
    kwargs = {}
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
        "allowDroppingEngineTags": "allow_dropping_engine_tags",
        "parentTaskId": "parent_task_id",
        "resolution": "resolution",
        "objective": "objective",
        "nextAction": "next_action",
        "nextActionAgent": "next_action_agent",
        "blockers": "blockers",
        "questionForOperator": "question_for_operator",
        "autonomyBudget": "autonomy_budget",
    }
    for api_key, dal_key in field_map.items():
        val = getattr(body, api_key, None)
        if val is not None:
            kwargs[dal_key] = val
    # Auto-set resolved_at when status changes to DONE
    if body.status and body.status.upper() == "DONE":
        from datetime import datetime

        kwargs["resolved_at"] = datetime.now(UTC).isoformat()
    result = update_task(task_id, changed_by=actor_id, tenant_id=tenant_id, **kwargs)
    # Handle transition validation errors
    if isinstance(result, dict) and "error" in result:
        return JSONResponse(result, status_code=422)
    if result:
        response = {"success": True, "id": task_id}
        if isinstance(result, dict):
            for key in ("warning", "tags", "kept_engine_tags"):
                if key in result:
                    response[key] = result[key]
        publish(
            "agent",
            "task.updated",
            {
                "task_id": task_id,
                "fields": list(kwargs.keys()),
                "agent_id": actor_id,
                "tenant_id": tenant_id,
            },
            source="bridge",
            tenant_id=tenant_id,
        )
        # Auto-send review_requested notification when moving to REVIEW
        if body.status and body.status.upper() == "REVIEW" and actor_id:
            send_notification(
                from_agent=actor_id,
                to_agent="main",
                notification_type="review_requested",
                subject=f"Review requested: {task_id}",
                task_id=task_id,
                tenant_id=tenant_id,
            )
        return response
    return JSONResponse({"error": "task not found"}, status_code=404)


@router.post("/tasks/{task_id}/resolve")
def api_resolve_task(
    task_id: str,
    body: dict,
    request: Request,
    actor_id: str | None = Depends(get_actor_id),
    tenant_id: str = Depends(get_tenant_id),
):
    resolution = body.get("resolution", "")
    if not resolution:
        return JSONResponse({"error": "resolution required"}, status_code=400)
    # A signed-in owner or admin of this tenant may resolve a task that waits on
    # a person. Anybody else needs the name rule in resolve_task.
    ok = resolve_task(
        task_id,
        resolution,
        agent_id=actor_id,
        tenant_id=tenant_id,
        by_operator=is_tenant_operator(request),
    )
    if isinstance(ok, dict) and "error" in ok:
        return JSONResponse(ok, status_code=422)
    if ok:
        publish(
            "agent",
            "task.resolved",
            {
                "task_id": task_id,
                "resolution": resolution,
                "agent_id": actor_id,
                "tenant_id": tenant_id,
            },
            source="bridge",
            tenant_id=tenant_id,
        )
        return {"success": True, "id": task_id}
    return JSONResponse({"error": "task not found"}, status_code=404)


@router.post("/tasks/{task_id}/approve")
def api_approve_task(
    task_id: str,
    body: ApproveTaskRequest,
    actor_id: str | None = Depends(get_actor_id),
    tenant_id: str = Depends(get_tenant_id),
):
    reviewer = actor_id or "helm-user"
    result = approve_task(task_id, body.resolution, reviewer, tenant_id=tenant_id)
    if isinstance(result, dict) and "error" in result:
        return JSONResponse(result, status_code=422)
    if result:
        publish(
            "agent",
            "task.approved",
            {
                "task_id": task_id,
                "reviewer": reviewer,
                "tenant_id": tenant_id,
            },
            source="bridge",
            tenant_id=tenant_id,
        )
        return {"success": True, "id": task_id}
    return JSONResponse({"error": "task not found"}, status_code=404)


@router.post("/tasks/{task_id}/reject")
def api_reject_task(
    task_id: str,
    body: RejectTaskRequest,
    actor_id: str | None = Depends(get_actor_id),
    tenant_id: str = Depends(get_tenant_id),
):
    reviewer = actor_id or "helm-user"
    result = reject_task(
        task_id,
        body.reason,
        reviewer,
        change_requests=body.changeRequests,
        tenant_id=tenant_id,
    )
    if isinstance(result, dict) and "error" in result:
        return JSONResponse(result, status_code=422)
    if result:
        publish(
            "agent",
            "task.rejected",
            {
                "task_id": task_id,
                "reviewer": reviewer,
                "tenant_id": tenant_id,
            },
            source="bridge",
            tenant_id=tenant_id,
        )
        return {"success": True, "id": task_id}
    return JSONResponse({"error": "task not found"}, status_code=404)


@router.post("/tasks/{task_id}/answer")
def api_answer_task_question(
    task_id: str,
    body: AnswerQuestionRequest,
    actor_id: str | None = Depends(get_actor_id),
    tenant_id: str = Depends(get_tenant_id),
):
    """Operator answer to a planner-set question. Phase 4.

    Distinct from approve/reject: clears `question_for_operator` and
    `requires_human`, resets `escalation_count`, optionally advances status,
    records a `kind=answer` history row, and notifies the assigned agent.
    """
    by = actor_id or "helm-user"
    if not body.answer.strip():
        return JSONResponse({"error": "answer is required"}, status_code=422)
    result = answer_question(
        task_id=task_id,
        answer=body.answer,
        by=by,
        advance_to=body.advanceTo,
        channel=body.channel,
        only_if_waiting=body.onlyIfWaiting,
        tenant_id=tenant_id,
    )
    # answer_question shares the error-dict return contract of reject_task /
    # update_task / approve_task: an invalid advance_to transition maps to 422,
    # matching every sibling task endpoint. 404 is reserved for a genuinely
    # missing task, so the client can still tell the two apart. (Empty answer
    # is also 422 above, as request validation.)
    if isinstance(result, dict) and "error" in result:
        return JSONResponse(result, status_code=422)
    # Task genuinely missing → 404.
    if not result:
        return JSONResponse({"error": "task not found"}, status_code=404)
    publish(
        "agent",
        "task.answered",
        {
            "task_id": task_id,
            "by": by,
            "channel": body.channel,
            "advance_to": body.advanceTo,
            "tenant_id": tenant_id,
        },
        source="bridge",
        tenant_id=tenant_id,
    )
    return {"success": True, "id": task_id}


@router.get("/tasks/{task_id}/history")
def api_get_task_history(
    task_id: str,
    limit: int = Query(50),
    tenant_id: str = Depends(get_tenant_id),
):
    history = get_task_history(task_id, limit=limit, tenant_id=tenant_id)
    return {"history": history, "count": len(history)}


@router.delete("/tasks/{task_id}")
def api_delete_task(
    task_id: str,
    tenant_id: str = Depends(get_tenant_id),
):
    if delete_task(task_id, tenant_id=tenant_id):
        return {"success": True, "id": task_id}
    return JSONResponse({"error": "task not found"}, status_code=404)
