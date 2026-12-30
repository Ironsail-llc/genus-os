"""Seeding helpers for the decision tests: two tenants with people, real Postgres."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest

from robothor.rooms.tests.conftest import committed_connection, rooms_db  # noqa: F401
from robothor.rooms.tests.staff import staff_db  # noqa: F401

if TYPE_CHECKING:
    from types import SimpleNamespace

TABLES = (
    "decision_notices",
    "decision_settings",
    "decision_owners",
    "crm_agent_notifications",
    "operation_audit",
    "operation_actions",
    "agent_questions",
    "workflow_approvals",
    "agent_runs",
    "crm_task_history",
)


@pytest.fixture
def db(staff_db, monkeypatch):  # noqa: F811
    from robothor.crm import dal as crm_dal
    from robothor.events import bus

    monkeypatch.setattr(crm_dal, "get_connection", committed_connection)
    monkeypatch.setattr(bus, "publish", lambda *a, **kw: None)
    try:
        yield staff_db
    finally:
        for table in TABLES:
            staff_db.cur.execute(
                f"DELETE FROM {table} WHERE tenant_id = ANY(%s)",  # noqa: S608
                ([staff_db.tenant, staff_db.other],),
            )


class Seed:
    """Writes one waiting thing of each kind in ``tenant``."""

    def __init__(self, db: SimpleNamespace, tenant: str | None = None):
        self.db = db
        self.tenant = tenant or db.tenant

    def _shift(self, table: str, row_id: str, created: str, expires: str) -> None:
        self.db.cur.execute(
            f"UPDATE {table} SET created_at = now() + %s::interval, "  # noqa: S608
            "expires_at = now() + %s::interval WHERE id = %s",
            (created, expires, row_id),
        )

    def action(
        self,
        kind: str = "acme.note",
        payload: dict[str, Any] | None = None,
        *,
        created: str = "-1 hour",
        expires: str = "1 day",
        **kw: Any,
    ) -> str:
        from robothor.operations.store import Operations

        action = Operations(self.tenant).propose(
            kind, f"key-{uuid.uuid4()}", payload or {"title": "Add a note"}, **kw
        )
        self._shift("operation_actions", action, created, expires)
        return action

    def practice(self, *, expires: str = "7 days", **extra: Any) -> str:
        return self.action("acme.act", envelope("observe", **extra), expires=expires)

    def question(
        self, text: str = "Which one?", *, expires: str = "1 day", created: str = "-1 hour", user=""
    ) -> str:
        from robothor.engine.agent_questions import ask_question

        run_id = str(uuid.uuid4())
        if user:
            self.db.cur.execute(
                "INSERT INTO agent_runs (id, tenant_id, agent_id, trigger_type, user_id, status) "
                "VALUES (%s, %s, 'main', 'webchat', %s, 'completed')",
                (run_id, self.tenant, user),
            )
        q = ask_question(
            run_id=run_id, agent_id="assistant", question=text, tenant_id=self.tenant
        ).id
        self._shift("agent_questions", q, created, expires)
        return str(q)

    def approval(
        self, prompt: str = "Send it?", *, expires: str = "1 day", created: str = "-1 hour"
    ) -> str:
        from robothor.engine.approvals import request_approval

        a = request_approval(
            run_id=str(uuid.uuid4()),
            workflow_id="weekly-report",
            step_id="confirm",
            prompt=prompt,
            tenant_id=self.tenant,
        ).id
        self._shift("workflow_approvals", a, created, expires)
        return str(a)

    def task(
        self,
        title: str = "Confirm the price list",
        *,
        status: str = "REVIEW",
        human: bool = True,
        assignee: str | None = None,
        due: str | None = None,
        question: str | None = None,
        created: str = "-1 hour",
    ) -> str:
        task_id = str(uuid.uuid4())
        self.db.cur.execute(
            "INSERT INTO crm_tasks (id, tenant_id, title, status, requires_human, assignee_id, "
            "due_at, question_for_operator, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, now() + %s::interval, %s, now() + %s::interval)",
            (task_id, self.tenant, title, status, human, assignee, due, question, created),
        )
        return task_id


def envelope(mode: str, **extra: Any) -> dict[str, Any]:
    """The envelope a plugin wraps a proposal in."""
    return {
        "plugin": "acme-plugin",
        "kind": "acme.reply",
        "payload": {"title": "Reply to Bob"},
        "rationale": "Bob asked twice",
        "class": "reply",
        "rules_version": "3",
        "mode": mode,
        **extra,
    }


@pytest.fixture
def seed(db):
    return Seed(db)


@pytest.fixture
def decisions(db):
    from robothor.decisions.store import Decisions

    return Decisions(db.tenant)
