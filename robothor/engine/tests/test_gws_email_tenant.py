"""Outbound mail CRM evidence follows the tool actor's tenant."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import Mock

import pytest

from robothor.db.connection import effective_tenant
from robothor.engine.tools.handlers import gws

CHILD = "test-tenant"
ROOT = "default"
ADDRESS = "shared@example.com"


class Mail:
    def get_thread(self, thread_id: str, *, fmt: str) -> dict:
        return {
            "messages": [
                {
                    "payload": {
                        "headers": [
                            {"name": "From", "value": ADDRESS},
                            {"name": "Subject", "value": "Question"},
                        ]
                    }
                }
            ]
        }

    def send(self, raw: str, *, thread_id: str | None = None) -> dict:
        return {"id": "sent-1", "threadId": thread_id or "thread-1"}

    def reply(self, raw: str, *, thread_id: str) -> dict:
        return {"id": "sent-2", "threadId": thread_id}


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("gws_gmail_send", {"to": ADDRESS, "subject": "Question", "body": "Text"}),
        ("gws_gmail_reply", {"thread_id": "thread-1", "body": "Text"}),
    ],
)
def test_mail_write_through_receives_actor_tenant(monkeypatch, tool, args):
    monkeypatch.setenv("ROBOTHOR_TENANT_ID", ROOT)
    monkeypatch.setattr(gws, "_dnc_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(gws, "_mail", lambda: Mail())
    record = Mock()
    monkeypatch.setattr(gws, "_record_sent_email", record)

    result = gws._handle_gws_tool(tool, args, tenant_id=CHILD)

    assert result["id"].startswith("sent-")
    assert record.call_args.kwargs["tenant_id"] == CHILD


def test_missing_actor_tenant_never_checks_out_crm_connection(monkeypatch):
    from robothor.db import connection

    checkout = Mock(side_effect=AssertionError("unexpected database checkout"))
    monkeypatch.setattr(connection, "get_connection", checkout)

    gws._record_sent_email(
        result={"id": "sent-1", "threadId": "thread-1"},
        to=ADDRESS,
        cc="",
        subject="Question",
        body="Text",
    )

    checkout.assert_not_called()


class Cursor:
    def __init__(self, calls: list[tuple[str, tuple]]) -> None:
        self.calls = calls
        self.sql = ""
        self.params: tuple = ()

    def execute(self, sql: str, params: tuple) -> None:
        self.sql = sql
        self.params = params
        self.calls.append((sql, params))

    def fetchone(self):
        if "INSERT INTO message_thread" in self.sql:
            return ("thread-row",)
        if "INSERT INTO message\n" in self.sql:
            return ("message-row", True)
        if "FROM contact_identifiers" in self.sql:
            # The same address names different people in two tenants.
            return ("person-child" if CHILD in self.params else "person-root",)
        return None


class Connection:
    def __init__(self, calls: list[tuple[str, tuple]]) -> None:
        self.calls = calls

    def cursor(self) -> Cursor:
        return Cursor(self.calls)

    def commit(self) -> None:
        pass


def test_child_mail_and_person_lookup_bind_and_filter_tenant(monkeypatch):
    from robothor.db import connection

    monkeypatch.setenv("ROBOTHOR_TENANT_ID", ROOT)
    calls: list[tuple[str, tuple]] = []
    checkouts: list[str] = []

    @contextmanager
    def fake_connection():
        checkouts.append(effective_tenant())
        yield Connection(calls)

    monkeypatch.setattr(connection, "get_connection", fake_connection)

    gws._record_sent_email(
        result={"id": "sent-1", "threadId": "thread-1"},
        to=ADDRESS,
        cc="",
        subject="Question",
        body="Text",
        tenant_id=CHILD,
    )

    assert checkouts == [CHILD, CHILD]
    thread = next(params for sql, params in calls if "INSERT INTO message_thread" in sql)
    message = next(params for sql, params in calls if "INSERT INTO message\n" in sql)
    participant = next(params for sql, params in calls if "INSERT INTO message_participant" in sql)
    lookup_sql, lookup_params = next(
        (sql, params) for sql, params in calls if "FROM contact_identifiers" in sql
    )
    assert thread[0] == message[0] == participant[0] == CHILD
    assert "ci.tenant_id" in lookup_sql and "p.tenant_id" in lookup_sql
    assert CHILD in lookup_params
    assert participant[3] == "person-child"


def test_provider_receipt_survives_crm_persistence_failure(monkeypatch):
    from robothor.db import connection

    monkeypatch.setenv("ROBOTHOR_TENANT_ID", ROOT)
    monkeypatch.setattr(gws, "_dnc_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(gws, "_mail", lambda: Mail())
    monkeypatch.setattr(connection, "get_connection", Mock(side_effect=RuntimeError("offline")))

    result = gws._handle_gws_tool(
        "gws_gmail_send",
        {"to": ADDRESS, "subject": "Question", "body": "Text"},
        tenant_id=CHILD,
    )

    assert result == {"id": "sent-1", "threadId": "thread-1"}


@pytest.mark.parametrize("available", [True, False])
def test_recipient_preference_retries_in_actor_scope_and_restores_caller(monkeypatch, available):
    from psycopg2 import OperationalError

    from robothor.crm import dal
    from robothor.db.connection import tenant_scope

    scopes = []

    def lookup(addresses, tenant_id):
        scopes.append((tenant_id, effective_tenant()))
        if len(scopes) == 1 or not available:
            raise OperationalError("transient read failure")
        return set(addresses)

    monkeypatch.setattr(dal, "do_not_contact_emails", lookup)
    monkeypatch.setattr(gws, "_DNC_RETRY_DELAY_SECONDS", 0)
    monkeypatch.setattr(gws, "_dnc_mode", lambda: "enforce")
    with tenant_scope(ROOT):
        result = gws._dnc_refusal("gws_gmail_send", ADDRESS, tenant_id=CHILD)
        assert effective_tenant() == ROOT

    assert scopes == [(CHILD, CHILD), (CHILD, CHILD)]
    assert result and result["guard"] == "do_not_contact"
    assert (ADDRESS in result["error"]) is available
