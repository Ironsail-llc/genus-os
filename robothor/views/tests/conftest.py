"""Two companies with the same kinds of records, for the views tests.

Runs inside the rolled-back ``db_conn`` transaction, as ``robothor_app`` with
row-level security on, bound to the tenant each test names (``as_tenant``).
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from robothor.rooms.access import Actor, room_session_key
from tests.rls_app_role import app_role  # noqa: F401 - pytest fixture

ROLES = ("owner", "admin", "member", "user", "viewer")


def _company(cur: Any, tenant: str, word: str) -> SimpleNamespace:
    cur.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, %s)", (tenant, word))
    people = {role: str(uuid.uuid4()) for role in ROLES}
    for role, user_id in people.items():
        cur.execute(
            "INSERT INTO user_accounts (id, tenant_id, email, display_name, role) "
            "VALUES (%s, %s, %s, %s, %s)",
            (user_id, tenant, f"{role}-{tenant}@example.com", f"{word} {role}", role),
        )

    def insert(table: str, **values: Any) -> str:
        row_id = str(uuid.uuid4())
        values = {"id": row_id, "tenant_id": tenant, **values}
        cur.execute(
            f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join(['%s'] * len(values))})",
            tuple(values.values()),
        )
        return row_id

    firm = insert("crm_companies", name=f"{word} Clinic", employees=12, address_city="Oslo")
    alice = insert(
        "crm_people", first_name="Alice", last_name=word, email="alice@example.com",
        company_id=firm, city="Oslo",
    )  # fmt: skip
    bob = insert("crm_people", first_name="Bob", last_name=word)
    tasks = {
        status: insert(
            "crm_tasks", title=f"{word} {status}", status=status, priority=priority,
            person_id=alice, assigned_to_agent="helper",
        )
        for status, priority in (
            ("TODO", "urgent"), ("IN_PROGRESS", "low"), ("REVIEW", "high"), ("DONE", "normal"),
        )
    }  # fmt: skip
    needs = insert(
        "crm_tasks", title=f"{word} needs a person", status="IN_PROGRESS", requires_human=True
    )
    rooms = {}
    for title, member in (("Shared", people["member"]), ("Private", people["admin"])):
        room = str(uuid.uuid4())
        insert(
            "rooms", id=room, kind="report", title=f"{word} {title}", agent_id="main",
            session_key=room_session_key("main", room), created_by=member,
        )  # fmt: skip
        cur.execute(
            "INSERT INTO room_members (tenant_id, room_id, user_id, assigned) "
            "VALUES (%s, %s, %s, TRUE)",
            (tenant, room, member),
        )
        rooms[title] = room
    run = insert("agent_runs", agent_id="helper", trigger_type="cron", status="completed")
    return SimpleNamespace(
        tenant=tenant, firm=firm, alice=alice, bob=bob, tasks=tasks, needs=needs, rooms=rooms,
        run=run, people=people,
        actor=lambda role, **over: Actor(people[role], role, tenant, **over),
    )  # fmt: skip


@pytest.fixture
def firms(db_conn) -> SimpleNamespace:
    suffix = uuid.uuid4().hex[:8]
    with db_conn.cursor() as cur:
        return SimpleNamespace(
            ours=_company(cur, f"test-tenant-{suffix}", "North"),
            theirs=_company(cur, f"test-tenant-other-{suffix}", "South"),
        )


@pytest.fixture
def ours(firms, app_role):  # noqa: F811
    """Our company, with the process bound to it as a bridge request is."""
    from robothor.db.connection import tenant_scope

    with tenant_scope(firms.ours.tenant):
        yield firms.ours
