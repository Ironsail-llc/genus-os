"""The lists a view may read.

A source is a fixed ``FROM``, a scope built from the caller, and a list of
fields. A field's SQL is written here and nowhere else; a request can only name
a field by its key. Adding a source means adding an entry to ``SOURCES``.

Every scope names the caller's tenant itself. Row-level security is the second
lock, not the only one.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from robothor.crm.records import (
    ACTIVE_LINK,
    COMPANY_SEARCH,
    COMPANY_TABLES,
    PEOPLE_COUNT,
    PEOPLE_SEARCH,
    PEOPLE_TABLES,
    SHOWN_COMPANY,
    UNLINKED,
    activity_sql,
)
from robothor.views.errors import InvalidView, ViewForbidden

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from robothor.rooms.access import Actor

FieldType = Literal["text", "number", "date", "boolean", "badge"]

ADMIN_ROLES = frozenset({"owner", "admin"})
WORKING_ROLES = ADMIN_ROLES | {"member", "user"}
HUMAN_ROLES = WORKING_ROLES | {"viewer"}


@dataclass(frozen=True)
class Statement:
    """SQL text made of this module's own words, and its parameters."""

    sql: str
    values: tuple[Any, ...] = ()


@dataclass(frozen=True)
class Linked:
    """How a field is matched when a row has many of it: a person's companies,
    and their role at each. A filter asks whether any one of them fits."""

    #: ``FROM ... WHERE ...`` for the links of a row, and the value on a link.
    links: str
    column: str
    #: True when the row has none.
    blank: str
    #: The same value where the row itself holds one.
    own: str = ""
    #: Fields that are said of the same link: a role *at that company*.
    same_link: tuple[str, ...] = ()


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    type: FieldType
    sql: str
    sortable: bool = True
    filterable: bool = True
    #: Read and filtered on, but not offered as a column (an id).
    hidden: bool = False
    #: Included in the free-text search.
    searched: bool = False
    #: ``(value, label)`` for a badge with a fixed set.
    options: tuple[tuple[str, str], ...] = ()
    #: What to order by when the value itself does not sort sensibly.
    order_sql: str = ""
    #: ``(action, input)`` that changes this cell in place.
    edit: tuple[str, str] | None = None
    linked: Linked | None = None


@dataclass(frozen=True)
class Source:
    name: str
    label: str
    ref_type: str
    roles: frozenset[str]
    #: ``(actor, extra) -> (FROM ..., WHERE ...)``. ``extra`` is what only the
    #: host process can supply (the agent list).
    scope: Callable[[Actor, Extra], tuple[Statement, Statement]]
    fields: Mapping[str, Field]
    default_columns: tuple[str, ...]
    default_sort: tuple[tuple[str, str], ...]
    #: What a timeline is ordered by, and the field that names a row.
    date_field: str
    title_field: str
    #: SQL for the row's revision: an integer that changes whenever it does.
    rev_sql: str = "NULL"
    #: The test of one searched word, ``{word}`` being the parameter, where the
    #: list is searched as its own screen is. Else the ``searched`` fields.
    search_sql: str = ""


@dataclass(frozen=True)
class Extra:
    #: The acting tenant's agents as ``{id, name, department, model}``.
    agents: Callable[[str], Sequence[Mapping[str, Any]]] | None = None


NO_EXTRA = Extra()


def _fields(*fields: Field) -> dict[str, Field]:
    return {f.key: f for f in fields}


def micros(column: str) -> str:
    """A timestamp as whole microseconds: exact, and safe in a JSON number."""
    return f"(extract(epoch FROM {column}) * 1000000)::bigint"


# ─── people and companies ────────────────────────────────────────────────
#
# Tables, links, activity and search are the Records screen's own
# (robothor/crm/records.py), so a list saved from it holds the same rows.


def _people(actor: Actor, _: Extra) -> tuple[Statement, Statement]:
    # Below admin an assistant chat is neither shown nor counted, as in Records.
    counts = activity_sql(contact_only=actor.role not in ADMIN_ROLES)
    return (
        Statement(
            f"{PEOPLE_TABLES} LEFT JOIN LATERAL (SELECT max(t.occurred_at) AS last_at "  # noqa: S608
            "FROM timeline_activity t WHERE t.tenant_id = p.tenant_id AND t.person_id = p.id "
            f"AND {counts}) activity ON true"
        ),
        Statement("p.tenant_id = %s AND p.deleted_at IS NULL", (actor.tenant_id,)),
    )


_PEOPLE = Source(
    name="people",
    label="People",
    ref_type="person",
    roles=HUMAN_ROLES,
    scope=_people,
    fields=_fields(
        Field("id", "Id", "text", "p.id", hidden=True, sortable=False),
        Field(
            "name",
            "Name",
            "text",
            "btrim(concat_ws(' ', NULLIF(p.first_name, ''), NULLIF(p.last_name, '')))",
            searched=True,
        ),
        Field("first_name", "First name", "text", "p.first_name", edit=("person.edit", "first_name")),
        Field("last_name", "Last name", "text", "p.last_name", edit=("person.edit", "last_name")),
        Field("email", "Email", "text", "p.email", searched=True, edit=("person.edit", "email")),
        Field("phone", "Phone", "text", "p.phone", searched=True, edit=("person.edit", "phone")),
        Field(
            "job_title", "Job title", "text", "p.job_title", searched=True,
            edit=("person.edit", "job_title"),
        ),
        Field(
            "company", "Company", "text",
            f"coalesce((SELECT ac.name {ACTIVE_LINK} ORDER BY lower(ac.name), ac.id LIMIT 1), c.name)",
            searched=True, order_sql=SHOWN_COMPANY,
            linked=Linked(ACTIVE_LINK, "ac.name", UNLINKED, own="c.name"),
        ),
        Field(
            "company_id", "Company id", "text", "p.company_id", hidden=True, sortable=False,
            linked=Linked(ACTIVE_LINK, "a.company_id::text", UNLINKED, own="p.company_id::text"),
        ),
        Field(
            "role", "Role", "text",
            f"(SELECT string_agg(DISTINCT a.role, ', ' ORDER BY a.role) {ACTIVE_LINK})",
            linked=Linked(
                ACTIVE_LINK, "a.role", f"NOT EXISTS (SELECT 1 {ACTIVE_LINK})",
                same_link=("company", "company_id"),
            ),
        ),
        Field("last_activity_at", "Last activity", "date", "activity.last_at"),
        Field("city", "City", "text", "p.city", edit=("person.edit", "city")),
        Field(
            "do_not_contact", "Do not contact", "boolean", "p.do_not_contact",
            edit=("person.edit", "do_not_contact"),
        ),
        Field("created_at", "Added", "date", "p.created_at"),
        Field("updated_at", "Last changed", "date", "p.updated_at"),
    ),
    default_columns=("name", "company", "job_title", "email", "updated_at"),
    default_sort=(("updated_at", "desc"),),
    date_field="created_at",
    title_field="name",
    rev_sql=micros("p.updated_at"),
    search_sql=PEOPLE_SEARCH,
)  # fmt: skip


def _companies(actor: Actor, _: Extra) -> tuple[Statement, Statement]:
    return (
        Statement(
            f"{COMPANY_TABLES} {PEOPLE_COUNT % {'tenant': '%s'}}",
            (actor.tenant_id, actor.tenant_id),
        ),
        Statement("c.tenant_id = %s AND c.deleted_at IS NULL", (actor.tenant_id,)),
    )


_COMPANIES = Source(
    name="companies",
    label="Companies",
    ref_type="company",
    roles=HUMAN_ROLES,
    scope=_companies,
    fields=_fields(
        Field("id", "Id", "text", "c.id", hidden=True, sortable=False),
        Field("name", "Name", "text", "c.name", searched=True, edit=("company.edit", "name")),
        Field(
            "domain", "Website", "text", "c.domain_name", searched=True,
            edit=("company.edit", "domain"),
        ),
        Field("employees", "Employees", "number", "c.employees", edit=("company.edit", "employees")),
        Field("city", "City", "text", "c.address_city", searched=True, edit=("company.edit", "city")),
        Field("country", "Country", "text", "c.address_country", edit=("company.edit", "country")),
        Field("parent", "Part of", "text", "parent.name", searched=True),
        Field("people", "People", "number", "coalesce(linked.people_count, 0)"),
        Field("ideal_customer", "Ideal customer", "boolean", "c.ideal_customer_profile",
              edit=("company.edit", "ideal_customer")),
        Field("created_at", "Added", "date", "c.created_at"),
        Field("updated_at", "Last changed", "date", "c.updated_at"),
    ),
    default_columns=("name", "domain", "people", "city", "updated_at"),
    default_sort=(("updated_at", "desc"),),
    date_field="created_at",
    title_field="name",
    rev_sql=micros("c.updated_at"),
    search_sql=COMPANY_SEARCH,
)  # fmt: skip


# ─── tasks ───────────────────────────────────────────────────────────────

TASK_STATUSES = (
    ("TODO", "To do"),
    ("IN_PROGRESS", "In progress"),
    ("REVIEW", "In review"),
    ("DONE", "Done"),
)
TASK_PRIORITIES = (("low", "Low"), ("normal", "Normal"), ("high", "High"), ("urgent", "Urgent"))


def _rank(column: str, values: Sequence[tuple[str, str]]) -> str:
    whens = " ".join(f"WHEN '{value}' THEN {i}" for i, (value, _) in enumerate(values))
    return f"CASE {column} {whens} END"


def _tasks(actor: Actor, _: Extra) -> tuple[Statement, Statement]:
    return (
        Statement(
            "crm_tasks t "
            "LEFT JOIN crm_people p "
            "ON p.id = t.person_id AND p.tenant_id = t.tenant_id AND p.deleted_at IS NULL "
            "LEFT JOIN crm_companies c "
            "ON c.id = t.company_id AND c.tenant_id = t.tenant_id AND c.deleted_at IS NULL "
            "LEFT JOIN user_accounts u ON u.id = t.assignee_id AND u.tenant_id = t.tenant_id"
        ),
        Statement("t.tenant_id = %s AND t.deleted_at IS NULL", (actor.tenant_id,)),
    )


_TASKS = Source(
    name="tasks",
    label="Tasks",
    ref_type="task",
    roles=HUMAN_ROLES,
    scope=_tasks,
    fields=_fields(
        Field("id", "Id", "text", "t.id", hidden=True, sortable=False),
        Field("title", "Title", "text", "t.title", searched=True, edit=("task.update", "title")),
        Field("body", "Details", "text", "left(t.body, 4000)", sortable=False, searched=True),
        Field(
            "status", "Status", "badge", "t.status", options=TASK_STATUSES,
            order_sql=_rank("t.status", TASK_STATUSES), edit=("task.update", "status"),
        ),
        Field(
            "priority", "Priority", "badge", "t.priority", options=TASK_PRIORITIES,
            order_sql=_rank("t.priority", TASK_PRIORITIES), edit=("task.update", "priority"),
        ),
        Field("owner", "Owner", "text",
              "COALESCE(u.display_name, NULLIF(t.assigned_to_agent, ''))", searched=True),
        Field("due_at", "Due", "date", "t.due_at", edit=("task.update", "due_at")),
        Field("person", "Person", "text",
              "NULLIF(btrim(concat_ws(' ', p.first_name, p.last_name)), '')", searched=True),
        Field("person_id", "Person id", "text", "t.person_id", hidden=True, sortable=False),
        Field("company", "Company", "text", "c.name", searched=True),
        Field("company_id", "Company id", "text", "t.company_id", hidden=True, sortable=False),
        Field("needs_person", "Needs a person", "boolean", "COALESCE(t.requires_human, FALSE)"),
        Field("question", "Question", "text", "t.question_for_operator", sortable=False),
        Field("outcome", "Outcome", "text", "t.resolution", sortable=False),
        Field("created_by", "Created by", "text", "NULLIF(t.created_by_agent, '')"),
        Field("created_at", "Created", "date", "t.created_at"),
        Field("updated_at", "Last changed", "date", "t.updated_at"),
        Field("finished_at", "Finished", "date", "t.resolved_at"),
    ),
    default_columns=("title", "status", "priority", "owner", "due_at"),
    default_sort=(("updated_at", "desc"),),
    date_field="updated_at",
    title_field="title",
    rev_sql=micros("t.updated_at"),
)  # fmt: skip


# ─── what a run's status and start may be: RunStatus and TriggerType ─────

RUN_STATUSES = (
    ("pending", "Pending"),
    ("running", "Running"),
    ("completed", "Completed"),
    ("failed", "Failed"),
    ("timeout", "Timed out"),
    ("cancelled", "Cancelled"),
    ("skipped", "Skipped"),
    ("awaiting_approval", "Waiting for approval"),
)
RUN_TRIGGERS = (
    ("cron", "Schedule"),
    ("hook", "Hook"),
    ("event", "Event"),
    ("manual", "By hand"),
    ("telegram", "Telegram"),
    ("webchat", "Web chat"),
    ("slack", "Slack"),
    ("workflow", "Workflow"),
    ("sub_agent", "Another agent"),
    ("federation", "Connected instance"),
    ("webhook", "Webhook"),
    ("ide", "Editor"),
    ("channel_event", "Channel event"),
    ("channel", "Channel"),
)
ROOM_KINDS = (("report", "Report"), ("agent", "Agent"), ("task", "Task"), ("review", "Review"))


# ─── workspaces ──────────────────────────────────────────────────────────


def _workspaces(actor: Actor, _: Extra) -> tuple[Statement, Statement]:
    """The caller's own workspaces; every one of them for an owner or admin."""
    where = "r.tenant_id = %s AND r.archived_at IS NULL"
    values: tuple[Any, ...] = (actor.tenant_id,)
    if actor.role not in ADMIN_ROLES:
        where += (
            " AND EXISTS (SELECT 1 FROM room_members m WHERE m.tenant_id = r.tenant_id "
            "AND m.room_id = r.id AND m.user_id = %s::uuid)"
        )
        values += (actor.user_id,)
    return Statement("rooms r"), Statement(where, values)


_WORKSPACES = Source(
    name="workspaces",
    label="Workspaces",
    ref_type="workspace",
    roles=HUMAN_ROLES,
    scope=_workspaces,
    fields=_fields(
        Field("id", "Id", "text", "r.id", hidden=True, sortable=False),
        Field("title", "Title", "text", "r.title", searched=True),
        Field("kind", "Kind", "badge", "r.kind", options=ROOM_KINDS),
        Field("agent", "Agent", "text", "r.agent_id"),
        Field("paused", "Paused", "boolean", "r.paused"),
        Field("last_activity_at", "Last activity", "date", "r.last_activity_at"),
        Field("created_at", "Created", "date", "r.created_at"),
    ),
    default_columns=("title", "kind", "agent", "last_activity_at"),
    default_sort=(("last_activity_at", "desc"),),
    date_field="last_activity_at",
    title_field="title",
    rev_sql="r.rev::bigint",
)


# ─── agents and runs: owner and admin, as on the Admin screens ───────────


def _agents(actor: Actor, extra: Extra) -> tuple[Statement, Statement]:
    listed = extra.agents(actor.tenant_id) if extra.agents else []
    rows = [
        {key: agent.get(key) for key in ("id", "name", "department", "model")} for agent in listed
    ]
    return (
        Statement(
            "jsonb_to_recordset(%s::jsonb) AS a(id text, name text, department text, model text) "
            "CROSS JOIN (SELECT %s::text AS tenant_id) t "
            "LEFT JOIN agent_schedules s ON s.agent_id = a.id AND s.tenant_id = t.tenant_id",
            (json.dumps(rows), actor.tenant_id),
        ),
        Statement("a.id IS NOT NULL"),
    )


#: By the caller's company, not the schedule's: an agent started by a chat or a
#: hook has no schedule row.
_WEEK = (
    "(SELECT count(*) FROM agent_runs w WHERE w.agent_id = a.id "
    "AND w.tenant_id = t.tenant_id AND w.started_at > now() - interval '7 days'{more})"
)

_AGENTS = Source(
    name="agents",
    label="Agents",
    ref_type="agent",
    roles=ADMIN_ROLES,
    scope=_agents,
    fields=_fields(
        Field("id", "Id", "text", "a.id", hidden=True, sortable=False),
        Field("name", "Name", "text", "COALESCE(NULLIF(a.name, ''), a.id)", searched=True),
        Field("department", "Department", "text", "a.department", searched=True),
        Field("model", "Model", "text", "a.model"),
        Field("enabled", "Scheduled", "boolean", "s.enabled"),
        Field("last_status", "Last result", "badge", "s.last_status", options=RUN_STATUSES),
        Field("last_run_at", "Last run", "date", "s.last_run_at"),
        Field("next_run_at", "Next run", "date", "s.next_run_at"),
        Field("runs_7d", "Runs this week", "number", _WEEK.format(more="")),
        Field(
            "failures_7d",
            "Failures this week",
            "number",
            _WEEK.format(more=" AND w.status IN ('failed', 'timeout')"),
        ),
    ),
    default_columns=("name", "last_status", "last_run_at", "next_run_at", "failures_7d"),
    default_sort=(("name", "asc"),),
    date_field="last_run_at",
    title_field="name",
)


def _runs(actor: Actor, _: Extra) -> tuple[Statement, Statement]:
    from robothor.engine.analytics import exclude_benchmark_filter

    return (
        Statement("agent_runs r"),
        Statement(f"r.tenant_id = %s AND {exclude_benchmark_filter('r')}", (actor.tenant_id,)),
    )


_RUNS = Source(
    name="runs",
    label="Runs",
    ref_type="run",
    roles=ADMIN_ROLES,
    scope=_runs,
    fields=_fields(
        Field("id", "Id", "text", "r.id", hidden=True, sortable=False),
        Field("agent", "Agent", "text", "r.agent_id", searched=True),
        Field("status", "Status", "badge", "r.status", options=RUN_STATUSES),
        Field("trigger", "Started by", "badge", "r.trigger_type", options=RUN_TRIGGERS),
        Field("started_at", "Started", "date", "r.started_at"),
        Field("completed_at", "Finished", "date", "r.completed_at"),
        Field("duration_ms", "Duration (ms)", "number", "r.duration_ms"),
        Field("cost_usd", "Cost (USD)", "number", "r.total_cost_usd"),
        Field("model", "Model", "text", "r.model_used"),
        Field("delivery", "Delivery", "text", "r.delivery_status"),
        Field("error", "Error", "text", "left(r.error_message, 2000)", sortable=False, searched=True),
    ),
    default_columns=("agent", "status", "started_at", "duration_ms", "cost_usd"),
    default_sort=(("started_at", "desc"),),
    date_field="started_at",
    title_field="agent",
)  # fmt: skip


SOURCES: dict[str, Source] = {
    s.name: s for s in (_PEOPLE, _COMPANIES, _TASKS, _WORKSPACES, _AGENTS, _RUNS)
}
#: The source that lists each record type.
SOURCE_OF = {s.ref_type: s.name for s in SOURCES.values()}


def get_source(name: Any) -> Source:
    source = SOURCES.get(name) if isinstance(name, str) else None
    if source is None:
        raise InvalidView(f"unknown source {name!r}; use one of {', '.join(sorted(SOURCES))}")
    return source


def source_for(actor: Actor, name: Any) -> Source:
    """The source, when ``actor`` may read it."""
    source = get_source(name)
    if actor.is_service or actor.role not in source.roles:
        raise ViewForbidden(f"Your role cannot see {source.label.lower()}.")
    return source


def visible_columns(source: Source) -> tuple[Field, ...]:
    return tuple(f for f in source.fields.values() if not f.hidden)
