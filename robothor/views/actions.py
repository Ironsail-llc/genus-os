"""What a person may do to a record, and doing it.

Every label, input, confirmation and role lives in ``ACTIONS``. A view or an
assistant can only name an action; it cannot describe one, and no agent tool
imports this module's ``run_action``. The one caller is the bridge, for a
person who is signed in.

An action re-reads the record as the caller before it writes. ``expected_rev``
is the ``rev`` the row carried when it was drawn: a record that has changed
since is not written.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from robothor.views.errors import InvalidView, StaleRevision, ViewForbidden, ViewNotFound
from robothor.views.refs import REF_TYPES, RecordRef, parse_ref
from robothor.views.sources import (
    ADMIN_ROLES,
    HUMAN_ROLES,
    TASK_PRIORITIES,
    TASK_STATUSES,
    WORKING_ROLES,
    micros,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from robothor.rooms.access import Actor

InputType = Literal["text", "number", "boolean", "date", "select"]


@dataclass(frozen=True)
class Input:
    key: str
    label: str
    type: InputType = "text"
    required: bool = False
    #: May be sent as "" to clear what is there.
    clearable: bool = True
    multiline: bool = False
    limit: int = 500
    options: tuple[tuple[str, str], ...] = ()
    pattern: re.Pattern[str] | None = None
    hint: str = ""


@dataclass(frozen=True)
class Confirm:
    title: str
    body: str
    button: str


@dataclass(frozen=True)
class Action:
    id: str
    label: str
    targets: tuple[str, ...]
    roles: frozenset[str]
    inputs: tuple[Input, ...] = ()
    confirm: Confirm | None = None
    style: Literal["primary", "secondary", "destructive"] = "secondary"
    #: ``(field, values)``: the rows it applies to. A hint; the server decides.
    when: tuple[str, tuple[str, ...]] | None = None
    run: Callable[[Actor, RecordRef, dict[str, Any], int | None], Outcome] | None = None


@dataclass(frozen=True)
class Outcome:
    message: str
    #: The bus event to announce, or None. Identifiers only.
    event: str | None = None


# ─── input ───────────────────────────────────────────────────────────────

_EMAIL = re.compile(r"\A[^@\s]+@[^@\s]+\.[^@\s]+\Z")


def _check(field: Input, value: Any) -> Any:
    if field.type == "boolean":
        if not isinstance(value, bool):
            raise InvalidView(f"{field.label} must be true or false")
        return value
    if field.type == "number":
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 10_000_000:
            raise InvalidView(f"{field.label} must be a whole number, zero or more")
        return value
    if not isinstance(value, str) or len(value) > field.limit:
        raise InvalidView(f"{field.label} must be text of at most {field.limit} characters")
    if any(ch < " " and ch not in "\n\t" or "\ud800" <= ch <= "\udfff" for ch in value):
        raise InvalidView(f"{field.label} holds a character that cannot be stored")
    text = value.strip()
    if not text:
        if field.required or not field.clearable:
            raise InvalidView(f"{field.label} cannot be empty")
        return ""
    if field.type == "select" and text not in {v for v, _ in field.options}:
        raise InvalidView(f"{field.label} must be one of {', '.join(v for v, _ in field.options)}")
    if field.type == "date":
        try:
            moment = datetime.fromisoformat(text)
        except ValueError as exc:
            raise InvalidView(f"{field.label} must be a date such as 2030-01-31") from exc
        if not 1900 <= moment.year <= 2200:
            raise InvalidView(f"{field.label} is not a year this can hold")
        return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).isoformat()
    if field.pattern and not field.pattern.match(text):
        raise InvalidView(f"{field.label} is not in the right form")
    return text


def _checked(action: Action, given: Any) -> dict[str, Any]:
    if given is None:
        given = {}
    if not isinstance(given, dict):
        raise InvalidView("input must be an object")
    fields = {f.key: f for f in action.inputs}
    unknown = sorted(str(k) for k in set(given) - set(fields))
    if unknown:
        raise InvalidView(f"{action.id} takes no {', '.join(unknown)}")
    for field in action.inputs:
        if field.required and given.get(field.key) is None:
            raise InvalidView(f"{field.label} is required")
    return {k: _check(fields[k], v) for k, v in given.items() if v is not None}


# ─── the record as it is now ─────────────────────────────────────────────

_TABLES = {"person": "crm_people", "company": "crm_companies", "task": "crm_tasks"}


def _current(actor: Actor, ref: RecordRef, columns: str = "") -> dict[str, Any]:
    """The record's revision (and ``columns``), or ``ViewNotFound``."""
    from psycopg2.extras import RealDictCursor

    from robothor.db.connection import get_connection

    extra = f", {columns}" if columns else ""
    with get_connection(read_only=True) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            f"SELECT {micros('updated_at')} AS rev{extra} FROM {_TABLES[ref.type]} "
            "WHERE id = %s AND tenant_id = %s AND deleted_at IS NULL",
            (ref.id, actor.tenant_id),
        )
        row = cur.fetchone()
    if row is None:
        raise ViewNotFound(ref.id)
    return dict(row)


def _fresh(row: Mapping[str, Any], expected: int | None) -> None:
    if expected is not None and row["rev"] != expected:
        raise StaleRevision(int(row["rev"]))


def _written(
    actor: Actor, ref: RecordRef, result: bool | dict[str, Any], expected: int | None
) -> None:
    """Turn the data layer's answer into this layer's. A write it did not make
    is a record that changed or went between our read and its update."""
    if isinstance(result, dict) and "error" in result:
        raise InvalidView(str(result["error"]))
    if not result:
        _fresh(_current(actor, ref), expected)
        raise InvalidView("Nothing was saved. Try again.")


# ─── the actions ─────────────────────────────────────────────────────────


def _something(given: Mapping[str, Any]) -> None:
    if not given:
        raise InvalidView("nothing to change")


def _edit_person(
    actor: Actor, ref: RecordRef, given: dict[str, Any], expected: int | None
) -> Outcome:
    from robothor.crm.dal import update_person

    _something(given)
    _fresh(_current(actor, ref), expected)
    saved = update_person(ref.id, tenant_id=actor.tenant_id, expected_rev=expected, **given)
    _written(actor, ref, saved, expected)
    return Outcome("Saved.")


def _edit_company(
    actor: Actor, ref: RecordRef, given: dict[str, Any], expected: int | None
) -> Outcome:
    from robothor.crm.dal import update_company

    _something(given)
    _fresh(_current(actor, ref), expected)
    columns = {
        "domain": "domain_name",
        "city": "address_city",
        "country": "address_country",
        "ideal_customer": "ideal_customer_profile",
    }
    fields = {columns.get(k, k): v for k, v in given.items()}
    saved = update_company(ref.id, tenant_id=actor.tenant_id, expected_rev=expected, **fields)
    _written(actor, ref, saved, expected)
    return Outcome("Saved.")


def _update_task(
    actor: Actor, ref: RecordRef, given: dict[str, Any], expected: int | None
) -> Outcome:
    from robothor.crm.dal import send_notification, update_task

    _something(given)
    row = _current(actor, ref, "status")
    _fresh(row, expected)
    moving = "status" in given and given["status"] != row["status"]
    if moving and row["status"] == "REVIEW" and actor.role not in ADMIN_ROLES:
        raise ViewForbidden("This task is in review. An owner or admin decides it.")
    saved = update_task(
        ref.id,
        changed_by=actor.user_id,
        tenant_id=actor.tenant_id,
        expected_rev=row["rev"],  # only what was just checked, asked for or not
        **given,
    )
    _written(actor, ref, saved, row["rev"])
    if moving and given["status"] == "REVIEW":  # as the task route does
        send_notification(
            from_agent=actor.user_id,
            to_agent="main",
            notification_type="review_requested",
            subject=f"Review requested: {ref.id}",
            task_id=ref.id,
            tenant_id=actor.tenant_id,
        )
    return Outcome("Saved.", "task.updated")


def _complete_task(
    actor: Actor, ref: RecordRef, given: dict[str, Any], expected: int | None
) -> Outcome:
    """Finish a task. One in review, or one that needs a person, is a decision:
    an owner or admin makes it."""
    from robothor.crm.dal import announce_resolved, update_task

    def look() -> dict[str, Any]:
        row = _current(actor, ref, "status, COALESCE(requires_human, FALSE) AS requires_human")
        if row["status"] == "DONE":
            raise InvalidView("This task is already done.")
        if actor.role not in ADMIN_ROLES and (row["status"] == "REVIEW" or row["requires_human"]):
            raise ViewForbidden("An owner or admin has to finish this task.")
        return row

    row = look()
    _fresh(row, expected)
    if row["status"] == "REVIEW":
        return _approve_task(actor, ref, given, row["rev"])

    def move(status: str, rev: int, **fields: Any) -> None:
        saved = update_task(
            ref.id,
            changed_by=actor.user_id,
            tenant_id=actor.tenant_id,
            expected_rev=rev,
            status=status,
            **fields,
        )
        _written(actor, ref, saved, rev)

    if row["status"] == "TODO":  # the board's own rule: started, then done
        move("IN_PROGRESS", row["rev"])
        row = look()  # it may have become a decision in between
        if row["status"] != "IN_PROGRESS":
            raise StaleRevision(row["rev"])
    outcome = given.get("note") or "Completed"
    move("DONE", row["rev"], resolution=outcome, resolved_at=datetime.now(UTC).isoformat())
    announce_resolved(ref.id, outcome, actor.user_id, actor.tenant_id)
    return Outcome("Task completed.", "task.resolved")


def _approve_task(
    actor: Actor, ref: RecordRef, given: dict[str, Any], expected: int | None
) -> Outcome:
    from robothor.crm.dal import approve_task

    row = _current(actor, ref)
    _fresh(row, expected)
    saved = approve_task(
        ref.id,
        given.get("note") or "Approved",
        actor.user_id,
        tenant_id=actor.tenant_id,
        expected_rev=row["rev"],
    )
    _written(actor, ref, saved, row["rev"])
    return Outcome("Approved.", "task.approved")


def _reject_task(
    actor: Actor, ref: RecordRef, given: dict[str, Any], expected: int | None
) -> Outcome:
    from robothor.crm.dal import reject_task

    row = _current(actor, ref)
    _fresh(row, expected)
    saved = reject_task(
        ref.id,
        given["reason"],
        actor.user_id,
        tenant_id=actor.tenant_id,
        expected_rev=row["rev"],
    )
    _written(actor, ref, saved, row["rev"])
    return Outcome("Sent back.", "task.rejected")


_REVIEW = ("status", ("REVIEW",))
_OPEN = ("status", ("TODO", "IN_PROGRESS", "REVIEW"))

ACTIONS: dict[str, Action] = {
    a.id: a
    for a in (
        # Navigation: the app follows the record's link. Nothing runs here.
        Action("open", "Open", REF_TYPES, HUMAN_ROLES),
        Action(
            "person.edit",
            "Edit",
            ("person",),
            WORKING_ROLES,
            (
                Input("first_name", "First name", clearable=False, limit=200),
                Input("last_name", "Last name", limit=200),
                Input("email", "Email", limit=320, pattern=_EMAIL),
                Input("phone", "Phone", limit=50),
                Input("job_title", "Job title", limit=200),
                Input("city", "City", limit=200),
                Input("do_not_contact", "Do not contact", "boolean"),
            ),
            run=_edit_person,
        ),
        Action(
            "company.edit",
            "Edit",
            ("company",),
            WORKING_ROLES,
            (
                Input("name", "Name", clearable=False, limit=300),
                Input("domain", "Website", limit=253),
                Input("employees", "Employees", "number"),
                Input("city", "City", limit=200),
                Input("country", "Country", limit=200),
                Input("ideal_customer", "Ideal customer", "boolean"),
            ),
            run=_edit_company,
        ),
        Action(
            "task.update",
            "Edit",
            ("task",),
            WORKING_ROLES,
            (
                Input("title", "Title", clearable=False),
                Input(
                    "status",
                    "Status",
                    "select",
                    clearable=False,
                    options=tuple(s for s in TASK_STATUSES if s[0] != "DONE"),
                ),
                Input("priority", "Priority", "select", clearable=False, options=TASK_PRIORITIES),
                Input("due_at", "Due", "date", clearable=False, limit=40),
            ),
            run=_update_task,
        ),
        Action(
            "task.complete",
            "Complete",
            ("task",),
            WORKING_ROLES,
            (Input("note", "Outcome", multiline=True, limit=2000, hint="What came of it"),),
            when=_OPEN,
            run=_complete_task,
        ),
        Action(
            "task.approve",
            "Approve",
            ("task",),
            ADMIN_ROLES,
            (Input("note", "Note", multiline=True, limit=2000),),
            confirm=Confirm("Approve this task?", "It will be marked as done.", "Approve"),
            style="primary",
            when=_REVIEW,
            run=_approve_task,
        ),
        Action(
            "task.reject",
            "Send back",
            ("task",),
            ADMIN_ROLES,
            (
                Input(
                    "reason",
                    "What needs to change",
                    required=True,
                    multiline=True,
                    limit=2000,
                ),
            ),
            confirm=Confirm(
                "Send this task back?", "Whoever did it is asked to change it.", "Send back"
            ),
            style="destructive",
            when=_REVIEW,
            run=_reject_task,
        ),
    )
}


def _json(action: Action) -> dict[str, Any]:
    confirm = action.confirm
    return {
        "id": action.id,
        "label": action.label,
        "style": action.style,
        "input": [
            {
                "key": f.key,
                "label": f.label,
                "type": f.type,
                "required": f.required,
                "clearable": f.clearable,
                "multiline": f.multiline,
                **({"hint": f.hint} if f.hint else {}),
                **(
                    {"options": [{"value": v, "label": label} for v, label in f.options]}
                    if f.options
                    else {}
                ),
            }
            for f in action.inputs
        ],
        "confirm": {"title": confirm.title, "body": confirm.body, "button": confirm.button}
        if confirm
        else None,
        "when": {"field": action.when[0], "in": list(action.when[1])} if action.when else None,
    }


def available(actor: Actor, ref_type: str) -> list[dict[str, Any]]:
    """The actions ``actor`` may take on a ``ref_type``, as the app draws them."""
    if actor.is_service:
        return []
    return [_json(a) for a in ACTIONS.values() if ref_type in a.targets and actor.role in a.roles]


def get_action(name: Any) -> Action:
    action = ACTIONS.get(name) if isinstance(name, str) else None
    if action is None:
        raise InvalidView(f"unknown action {name!r}")
    return action


def run_action(
    actor: Actor, name: Any, target: Any, given: Any = None, expected_rev: Any = None
) -> tuple[RecordRef, Outcome]:
    """Do ``name`` to ``target`` as ``actor``. The role is checked first, so a
    refusal never says whether the record exists."""
    action = get_action(name)
    if actor.is_service or actor.role not in action.roles:
        raise ViewForbidden("Your role does not allow that.")
    if action.run is None:
        raise InvalidView(f"{action.id} is a link, not something to run")
    ref = parse_ref(target)
    if ref.type not in action.targets:
        raise InvalidView(f"{action.id} does not apply to a {ref.type.replace('_', ' ')}")
    checked = _checked(action, given)
    if expected_rev is not None and (
        not isinstance(expected_rev, int) or isinstance(expected_rev, bool)
    ):
        raise InvalidView("expectedRev must be a whole number")
    return ref, action.run(actor, ref, checked, expected_rev)
