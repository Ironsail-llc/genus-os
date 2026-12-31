"""The Inbox: everything waiting on a person, as one paged list.

``robothor.decisions`` holds the rules; this file is who may ask and what the
browser gets back. Nothing here decides a single item. That stays where it was:
``POST /api/approvals/{kind}/{id}`` for an action, a question or a workflow
approval, and ``POST /api/tasks/{id}/approve|reject|answer|resolve`` for a task.
Group review is the one exception, and it goes item by item through the same
ledger call.

**Who.** An owner or admin of the acting tenant sees and manages the tenant's
items. A ``member`` or ``user`` sees only the actions
``robothor.rooms.approvals`` proves are theirs (``scope: "own"``), may put their
own expired ones away or propose them again, and may set their own daily
summary. Nobody else gets in. An id outside the caller's reach is a 404,
whether or not it exists.

**Titles, bodies and emails in a response are data somebody else wrote.** The
browser renders them as text.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from robothor.db.connection import tenant_scope
from robothor.decisions.rules import inner_payload
from robothor.decisions.store import (
    EXPIRED_DAYS,
    MAX_PAGE,
    STATES,
    Decisions,
    NotFound,
    Refused,
    item_link,
)
from robothor.operations.store import Conflict
from robothor.rooms.access import Actor
from robothor.rooms.approvals import list_member_actions, member_actor_id
from robothor.rooms.review import inbox_summaries
from routers._audit import audited
from routers._operator import is_tenant_operator, require_tenant_member, require_tenant_operator
from routers.approvals import _action_item

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/decisions", tags=["decisions"])

#: Other lists of work that show ONE line here instead of their items. Each is
#: called with the caller and returns rows ``{kind, id, question, link,
#: pending_count, room_id?, created_at?, expires_at?}`` they may see. The line
#: is counted once, and opened rather than answered.
SUMMARY_SOURCES: list[Callable[[Actor], list[dict[str, Any]]]] = [inbox_summaries]


class Party(BaseModel):
    """A person or a role."""

    userId: str | None = None
    role: str | None = None


class OwnerRequest(BaseModel):
    """What is left out is kept; null goes back to the default."""

    owner: Party | None = None
    backup: Party | None = None
    dueAt: datetime | None = None
    expectedRev: int | None = None


class GroupRequest(BaseModel):
    groupKey: str
    ids: list[str] = Field(max_length=500)


class GroupDecisionRequest(GroupRequest):
    approved: bool


class SettingsRequest(BaseModel):
    dailySummary: bool
    hour: int = 8
    timezone: str = "UTC"


# ─── what the browser gets ───────────────────────────────────────────────


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _party(row: dict[str, Any], which: str) -> dict[str, str]:
    if row[f"{which}_user_id"]:
        return {"userId": row[f"{which}_user_id"], "name": row[f"{which}_name"] or ""}
    return {"role": row[f"{which}_role"]}


def _actions(row: dict[str, Any]) -> list[str]:
    """What the caller may do with it now. The routes check again."""
    kind, state = row["kind"], row["state"]
    if state == "expired":
        first = {"question": ["answer"], "action": ["renew"] if row["renewable"] else []}
        return [*first.get(kind, []), "dismiss"]
    if state != "open":
        return []
    if kind == "question":
        return ["answer"]
    if kind != "task":
        return ["approve", "reject"]
    source = row["source"]
    if source["question_for_operator"]:
        return ["answer"]
    return {
        "REVIEW": ["approve", "reject"],
        "IN_PROGRESS": ["resolve", "answer"],
    }.get(source["status"] or "", ["answer"])


def _item(row: dict[str, Any]) -> dict[str, Any]:
    """The item in the shape ``GET /api/approvals`` lists, so one card reads both."""
    source, kind = row["source"], row["kind"]
    if kind == "action":
        item = _action_item(source)
        if inner_payload(source["payload"]) is not source["payload"]:
            item["rationale"] = str(source["payload"].get("rationale") or "")
        return item
    base = {
        "kind": kind,
        "id": row["id"],
        "run_id": source.get("run_id") or "",
        "agent_id": "",
        "question": row["title"],
        "detail": "",
        "options": [],
        "expires_at": _iso(row["expires_at"]),
        "created_at": _iso(row["created_at"]),
    }
    if kind == "question":
        return {**base, "agent_id": source["agent_id"], "options": list(source["options"] or [])}
    if kind == "workflow":
        return {**base, "detail": source["detail"]}
    return {
        **base,
        "agent_id": source["assigned_to_agent"] or "",
        "detail": source["body"] or "",
        "task_title": source["title"] or "",
        "task_status": source["status"] or "",
    }


def _ref(row: dict[str, Any]) -> dict[str, str] | None:
    """The record it is about, when there is one to open."""
    source = row["source"]
    if row["kind"] == "task":
        return {"type": "task", "id": row["id"]}
    if row["kind"] == "action":
        return {"type": "workspace", "id": source["room_id"]} if source["room_id"] else None
    return {"type": "run", "id": source["run_id"]} if source["run_id"] else None


def decision_json(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": row["kind"],
        "id": row["id"],
        "title": row["title"],
        "ref": _ref(row),
        "owner": _party(row, "owner"),
        "backup": _party(row, "backup"),
        "dueAt": _iso(row["due_at"]),
        "expiresAt": _iso(row["expires_at"]),
        "groupKey": row["group_key"],
        "groupLabel": row["group_label"],
        "groupable": bool(row["groupable"]) and row["state"] == "open",
        "createdAt": _iso(row["created_at"]),
        "state": row["state"],
        "reason": row["reason"],
        "rev": row["rev"],
        "link": item_link(row["kind"], row["id"]),
        "actions": _actions(row),
        "item": _item(row),
    }


def _summary_json(line: dict[str, Any]) -> dict[str, Any]:
    room = line.get("room_id")
    return {
        "kind": line["kind"],
        "id": str(line["id"]),
        "title": line["question"],
        "ref": {"type": "workspace", "id": str(room)} if room else None,
        "owner": {"role": "admin"},
        "backup": None,
        "dueAt": _iso(line.get("expires_at")),
        "expiresAt": None,
        "groupKey": line["kind"],
        "groupLabel": "Review lists",
        "groupable": False,
        "createdAt": _iso(line.get("created_at")),
        "state": "open",
        "reason": None,
        "rev": 0,
        "link": line["link"],
        "actions": ["open"],
        "item": line,
    }


def _summaries(actor: Actor) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for source in SUMMARY_SOURCES:
        try:
            out.extend(_summary_json(line) for line in source(actor))
        except Exception:
            logger.exception("an Inbox summary could not be read")
    return out


# ─── who is asking ───────────────────────────────────────────────────────


def _member(request: Request) -> Actor:
    member = require_tenant_member(request)
    return Actor(user_id=member.user_id, role=member.role, tenant_id=member.tenant_id)


def _user_id(request: Request) -> str:
    return str(request.state.auth.user_id)


def _own_listed(me: Actor, state: str) -> list[dict[str, Any]]:
    """Their rows as a list shows them: expired ones go back ``EXPIRED_DAYS``.
    An older one is still theirs to open and to dismiss (``_own_rows``)."""
    rows = _own_rows(me, state)
    if state != "expired":
        return rows
    since = datetime.now(UTC) - timedelta(days=EXPIRED_DAYS)
    return [r for r in rows if r["expires_at"] > since]


def _own_rows(me: Actor, state: str) -> list[dict[str, Any]]:
    if state == "practice":
        return []
    decisions = Decisions(me.tenant_id)
    rows = (
        decisions.get("action", a["id"])
        for a in list_member_actions(me, expired=state == "expired")
    )
    return [
        r
        for r in rows
        if r and r["state"] == state and not r["dismissed_at"] and not r["renewed_as"]
    ]


def _message(text: str, status: int) -> JSONResponse:
    return JSONResponse({"message": text}, status_code=status)


_NOT_HERE = "There is no such item here."


# ─── reading ─────────────────────────────────────────────────────────────


@router.get("")
def list_decisions(
    request: Request,
    state: str = Query("open"),
    owner: str = Query("all"),
    group: str | None = Query(None),
    q: str = Query("", max_length=200),
    limit: int = Query(50, ge=1, le=MAX_PAGE),
    offset: int = Query(0, ge=0),
) -> Any:
    """``{decisions, total, counts, groups, scope}``. Totals count every match,
    not the page. Summary lines come first, on the first page."""
    if state not in STATES:
        return _message(f"state must be one of {', '.join(STATES)}", 422)
    if not is_tenant_operator(request):
        return _list_own(_member(request), state, q.strip(), limit, offset)
    who = require_tenant_operator(request)
    me = _user_id(request)
    decisions = Decisions(who.tenant_id)
    with tenant_scope(who.tenant_id):
        lines = (
            _summaries(Actor(user_id=me, role=request.state.auth.role, tenant_id=who.tenant_id))
            if state == "open"
            else []
        )
        shown = lines if owner == "all" and group in (None, "", "review_summary") else []
        shown = [s for s in shown if q.strip().lower() in s["title"].lower()]
        first = shown[offset : offset + limit]
        try:
            page = decisions.page(
                state=state,
                owner=owner,
                user_id=me,
                group=group or None,
                q=q,
                limit=max(limit - len(first), 1),
                offset=max(offset - len(shown), 0),
            )
        except Refused as exc:
            return _message(str(exc), 422)
        counts = decisions.counts(user_id=me)
    rows = [decision_json(r) for r in page["rows"]] if len(first) < limit else []
    counts["open"] += len(lines)
    groups = page["groups"]
    if shown:
        groups = [
            {
                "key": "review_summary",
                "label": "Review lists",
                "count": len(shown),
                "groupable": False,
            },
            *groups,
        ]
    return {
        "decisions": [*first, *rows],
        "total": page["total"] + len(shown),
        "counts": counts,
        "groups": groups,
        "scope": "tenant",
    }


def _list_own(me: Actor, state: str, q: str, limit: int, offset: int) -> Any:
    """A member's own actions. A check that cannot be made lists nothing (503)."""
    try:
        with tenant_scope(me.tenant_id):
            rows = [decision_json(r) for r in _own_listed(me, state)]
            lines = _summaries(me) if state == "open" else []
            waiting = rows if state == "open" else _own_rows(me, "open")
            expired = rows if state == "expired" else _own_listed(me, "expired")
    except Exception:
        logger.exception("member decisions could not be listed")
        return _message("Your Inbox could not be read. Try again.", 503)
    everything = [*lines, *rows]
    if q:
        everything = [d for d in everything if q.lower() in d["title"].lower()]
    groups: dict[str, dict[str, Any]] = {}
    for d in everything:
        found = groups.setdefault(
            d["groupKey"],
            {"key": d["groupKey"], "label": d["groupLabel"], "count": 0, "groupable": False},
        )
        found["count"] += 1
    total_open = len(waiting) + len(lines)
    return {
        "decisions": everything[offset : offset + limit],
        "total": len(everything),
        "counts": {
            "open": total_open,
            "mine": total_open,
            "unassigned": 0,
            "overdue": 0,
            "expired": len(expired),
            "practice": 0,
        },
        "groups": list(groups.values()),
        "scope": "own",
    }


@router.get("/people")
def list_people(request: Request) -> Any:
    """Who an item can be given to."""
    who = require_tenant_operator(request)
    with tenant_scope(who.tenant_id):
        people = Decisions(who.tenant_id).people()
    return {"people": [{"userId": p["id"], "name": p["name"], "role": p["role"]} for p in people]}


@router.get("/settings")
def get_settings(request: Request) -> Any:
    """The caller's own daily summary."""
    tenant = _any_reader(request)
    with tenant_scope(tenant):
        return _settings_json(Decisions(tenant).settings(_user_id(request)))


@router.put("/settings")
def put_settings(body: SettingsRequest, request: Request) -> Any:
    """Change the caller's own daily summary, and nobody else's."""
    tenant = _any_reader(request)
    try:
        with tenant_scope(tenant):
            saved = Decisions(tenant).save_settings(
                _user_id(request),
                daily_summary=body.dailySummary,
                summary_hour=body.hour,
                timezone=body.timezone,
            )
    except Refused as exc:
        return _message(str(exc), 422)
    return _settings_json(saved)


def _any_reader(request: Request) -> str:
    """The acting tenant of anyone the Inbox admits."""
    if is_tenant_operator(request):
        return require_tenant_operator(request).tenant_id
    return require_tenant_member(request).tenant_id


def _settings_json(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "dailySummary": row["daily_summary"],
        "hour": row["summary_hour"],
        "timezone": row["timezone"],
    }


@router.get("/item/{kind}/{item_id}")
def get_decision(kind: str, item_id: str, request: Request) -> Any:
    """One item, in whatever state it is: a link to one that was settled says so."""
    if not is_tenant_operator(request):
        me = _member(request)
        with tenant_scope(me.tenant_id):
            own = [*_own_rows(me, "open"), *_own_rows(me, "expired")]
        row = next((r for r in own if (r["kind"], r["id"]) == (kind, item_id)), None)
    else:
        who = require_tenant_operator(request)
        with tenant_scope(who.tenant_id):
            row = Decisions(who.tenant_id).get(kind, item_id)
    return decision_json(row) if row else _message(_NOT_HERE, 404)


# ─── changing ────────────────────────────────────────────────────────────


@router.put("/item/{kind}/{item_id}/owner")
def put_owner(kind: str, item_id: str, body: OwnerRequest, request: Request) -> Any:
    """Name the owner, the backup or the due date of a waiting item."""
    who = require_tenant_operator(request)
    changes: dict[str, Any] = {}
    for field in ("owner", "backup"):
        if field in body.model_fields_set:
            party = getattr(body, field)
            changes[field] = {"user_id": party.userId, "role": party.role} if party else None
    if "dueAt" in body.model_fields_set:
        changes["due_at"] = body.dueAt
    try:
        with tenant_scope(who.tenant_id):
            row = Decisions(who.tenant_id).assign(
                kind, item_id, who.actor, expected_rev=body.expectedRev, **changes
            )
    except (NotFound, Refused, Conflict) as exc:
        return _refusal(request, "decision.assign", kind, item_id, exc)
    audited(request, "decision.assign", action=item_id, kind=kind)
    return decision_json(row)


def _refusal(request: Request, event: str, kind: str, item_id: str, exc: Exception) -> JSONResponse:
    status = 404 if isinstance(exc, NotFound) else 422 if isinstance(exc, Refused) else 409
    audited(request, event, action=item_id[:128], status="refused", kind=kind[:32], code=status)
    return _message(str(exc), status)


def _actor_for(request: Request, kind: str, item_id: str) -> tuple[str, str]:
    """``(tenant, actor)`` when the caller may put ``item`` away or propose it
    again: an operator any of the tenant's, a member only their own expired one."""
    if is_tenant_operator(request):
        who = require_tenant_operator(request)
        return who.tenant_id, who.actor
    me = _member(request)
    with tenant_scope(me.tenant_id):
        if kind != "action" or item_id not in {r["id"] for r in _own_rows(me, "expired")}:
            raise NotFound(_NOT_HERE)
    return me.tenant_id, member_actor_id(me)


@router.post("/item/{kind}/{item_id}/dismiss")
def dismiss(kind: str, item_id: str, request: Request) -> Any:
    """Put an expired item away. It is kept, and nothing is executed."""
    try:
        tenant, actor = _actor_for(request, kind, item_id)
        with tenant_scope(tenant):
            Decisions(tenant).dismiss(kind, item_id, actor)
    except (NotFound, Refused, Conflict) as exc:
        return _refusal(request, "decision.dismiss", kind, item_id, exc)
    audited(request, "decision.dismiss", action=item_id, kind=kind)
    return {"dismissed": True}


@router.post("/item/{kind}/{item_id}/renew")
def renew(kind: str, item_id: str, request: Request) -> Any:
    """Propose an expired action again. The new one waits for its own verdict."""
    try:
        tenant, actor = _actor_for(request, kind, item_id)
        if kind != "action":
            raise Conflict("Only a proposal can be proposed again.")
        with tenant_scope(tenant):
            decisions = Decisions(tenant)
            fresh = decisions.renew(item_id, actor)
            row = decisions.get("action", fresh)
    except Refused as exc:
        return _refusal(request, "decision.renew", kind, item_id, Conflict(str(exc)))
    except (NotFound, Conflict) as exc:
        return _refusal(request, "decision.renew", kind, item_id, exc)
    audited(request, "decision.renew", action=item_id, kind=kind, renewed_as=fresh)
    return decision_json(row) if row else _message(_NOT_HERE, 404)


# ─── group review ────────────────────────────────────────────────────────


@router.post("/group/preview")
def preview_group(body: GroupRequest, request: Request) -> Any:
    """Exactly what a group decision would cover, item by item. Changes nothing."""
    who = require_tenant_operator(request)
    try:
        with tenant_scope(who.tenant_id):
            items = Decisions(who.tenant_id).preview_group(body.groupKey, body.ids)
    except Refused as exc:
        return _message(str(exc), 422)
    return {
        "items": [
            {
                "kind": "action",
                "id": i["id"],
                "ok": i["ok"],
                "message": i["message"],
                "title": i["row"]["title"] if i["row"] else "",
                "detail": _item(i["row"])["detail"] if i["row"] else "",
                "envelope": _item(i["row"])["envelope"] if i["row"] else {},
            }
            for i in items
        ]
    }


@router.post("/group")
def decide_group(body: GroupDecisionRequest, request: Request) -> Any:
    """Decide the chosen items of one group. Each is checked again now, and each
    has its own result; one that was refused changes nothing for the others."""
    who = require_tenant_operator(request)
    try:
        with tenant_scope(who.tenant_id):
            results = Decisions(who.tenant_id).decide_group(
                body.groupKey, body.ids, body.approved, who.actor
            )
    except Refused as exc:
        return _message(str(exc), 422)
    decision = "approved" if body.approved else "rejected"
    for result in results:
        audited(
            request,
            "approval.answer",
            action=result["id"][:128],
            status="ok" if result["settled"] else "error",
            kind="action",
            settled=result["settled"],
            decision=decision,
            decided_by=who.actor,
            tenant_id=who.tenant_id,
            group=True,
        )
    return {
        "settled": sum(r["settled"] for r in results),
        "decision": decision,
        "results": [{"kind": "action", **r} for r in results],
    }
