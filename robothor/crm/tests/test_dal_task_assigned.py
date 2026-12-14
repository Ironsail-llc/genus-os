"""The CRM publishes ``crm:task.assigned`` when a task's agent is set or changes."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

ASSIGNED_KEYS = {
    "task_id",
    "assigned_to_agent",
    "tags",
    "person_id",
    "company_id",
    "created_by_agent",
}


def _conn(fetchone=None, rowcount=1):
    cur = MagicMock()
    cur.fetchone.return_value = fetchone
    cur.fetchall.return_value = []
    cur.rowcount = rowcount
    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    return conn, cur


def _assigned(publish) -> list[dict]:
    return [c.kwargs for c in publish.call_args_list if c.kwargs["event_type"] == "task.assigned"]


class TestCreateTask:
    @patch("robothor.events.bus.publish")
    @patch("robothor.crm.dal.get_connection")
    @patch("robothor.crm.dal._safe_audit")
    def test_created_with_an_agent_publishes_task_assigned(self, _audit, get_conn, publish):
        get_conn.return_value = _conn()[0]
        from robothor.crm.dal import create_task

        task_id = create_task(
            title="Look into it",
            assigned_to_agent="example-agent",
            created_by_agent="intake",
            tags=["escalation"],
            person_id="p-1",
            company_id="c-1",
            tenant_id="test-tenant",
        )

        events = _assigned(publish)
        assert len(events) == 1
        event = events[0]
        assert event["stream"] == "crm"
        assert event["actor"] == "intake"
        assert event["tenant_id"] == "test-tenant"
        assignment = event["payload"].pop("assignment_id")
        assert isinstance(assignment, str) and assignment
        assert event["payload"] == {
            "task_id": task_id,
            "assigned_to_agent": "example-agent",
            "tags": ["escalation"],
            "person_id": "p-1",
            "company_id": "c-1",
            "created_by_agent": "intake",
        }
        # task.created is still published as before
        assert [c.kwargs["event_type"] for c in publish.call_args_list].count("task.created") == 1

    @patch("robothor.events.bus.publish")
    @patch("robothor.crm.dal.get_connection")
    @patch("robothor.crm.dal._safe_audit")
    def test_created_without_an_agent_publishes_no_assignment(self, _audit, get_conn, publish):
        get_conn.return_value = _conn()[0]
        from robothor.crm.dal import create_task

        create_task(title="Unowned")
        assert _assigned(publish) == []


def _row(assignee):
    return {
        "status": "TODO",
        "assigned_to_agent": assignee,
        "tags": ["desk"],
        "person_id": "p-1",
        "company_id": None,
        "created_by_agent": "intake",
    }


class TestUpdateTask:
    @patch("robothor.events.bus.publish")
    @patch("robothor.crm.dal.get_connection")
    @patch("robothor.crm.dal._safe_audit")
    def test_reassignment_publishes_task_assigned(self, _audit, get_conn, publish):
        get_conn.return_value = _conn(fetchone=_row("main"))[0]
        from robothor.crm.dal import update_task

        ok = update_task(
            "t-1", changed_by="main", tenant_id="test-tenant", assigned_to_agent="example-agent"
        )

        assert ok is True
        events = _assigned(publish)
        assert len(events) == 1
        assert events[0]["actor"] == "main"
        assert events[0]["tenant_id"] == "test-tenant"
        assert events[0]["payload"].pop("assignment_id")
        assert events[0]["payload"] == {
            "task_id": "t-1",
            "assigned_to_agent": "example-agent",
            "tags": ["desk"],
            "person_id": "p-1",
            "company_id": None,
            "created_by_agent": "intake",
        }

    @patch("robothor.events.bus.publish")
    @patch("robothor.crm.dal.get_connection")
    @patch("robothor.crm.dal._safe_audit")
    def test_first_assignment_of_an_unowned_task_publishes(self, _audit, get_conn, publish):
        get_conn.return_value = _conn(fetchone=_row(None))[0]
        from robothor.crm.dal import update_task

        update_task("t-1", assigned_to_agent="example-agent", tags=["new"])
        events = _assigned(publish)
        assert len(events) == 1
        assert events[0]["payload"]["tags"] == ["new"]

    @patch("robothor.events.bus.publish")
    @patch("robothor.crm.dal.get_connection")
    @patch("robothor.crm.dal._safe_audit")
    def test_same_agent_again_publishes_nothing(self, _audit, get_conn, publish):
        get_conn.return_value = _conn(fetchone=_row("example-agent"))[0]
        from robothor.crm.dal import update_task

        update_task("t-1", assigned_to_agent="example-agent")
        assert _assigned(publish) == []

    @patch("robothor.events.bus.publish")
    @patch("robothor.crm.dal.get_connection")
    @patch("robothor.crm.dal._safe_audit")
    def test_unrelated_update_publishes_nothing(self, _audit, get_conn, publish):
        get_conn.return_value = _conn(fetchone=_row("main"))[0]
        from robothor.crm.dal import update_task

        update_task("t-1", title="Renamed", priority="high")
        assert _assigned(publish) == []

    @patch("robothor.events.bus.publish")
    @patch("robothor.crm.dal.get_connection")
    @patch("robothor.crm.dal._safe_audit")
    def test_missing_task_publishes_nothing(self, _audit, get_conn, publish):
        get_conn.return_value = _conn(fetchone=None, rowcount=0)[0]
        from robothor.crm.dal import update_task

        assert update_task("t-404", assigned_to_agent="example-agent") is False
        assert _assigned(publish) == []


class TestNoAssignmentPublished:
    @patch("robothor.events.bus.publish")
    @patch("robothor.crm.dal.get_connection")
    @patch("robothor.crm.dal._safe_audit")
    def test_unassigning_publishes_nothing(self, _audit, get_conn, publish):
        get_conn.return_value = _conn(fetchone=_row("main"))[0]
        from robothor.crm.dal import update_task

        update_task("t-1", assigned_to_agent="")
        assert _assigned(publish) == []

    @patch("robothor.events.bus.publish")
    @patch("robothor.crm.dal.get_connection")
    @patch("robothor.crm.dal._safe_audit")
    def test_a_task_created_without_publishing_its_assignment(self, _audit, get_conn, publish):
        get_conn.return_value = _conn()[0]
        from robothor.crm.dal import create_task

        create_task(
            title="An agent's own run", assigned_to_agent="example-agent", publish_assigned=False
        )
        assert _assigned(publish) == []
