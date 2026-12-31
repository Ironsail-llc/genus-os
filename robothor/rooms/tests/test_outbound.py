# ruff: noqa: F811 - pytest fixtures are imported and requested by name
"""A member's approved email from a task workspace (story E3), against real Postgres
and a fake mail transport.

The flow: in a task workspace whose open task is assigned to them, a member's
own interactive turn proposes an email (``room_propose_email``); nothing is
sent. The member approves it under the member rule; the engine's executor
claims it once, re-checks the approved hash and the do-not-contact list, sends
it from the company's assistant mailbox with Reply-To the member, and writes a
receipt into the workspace conversation. Rejection and expiry send nothing.
"""

from __future__ import annotations

import email
import threading
import uuid
from email import policy
from typing import Any

import pytest

from robothor.rooms.tests.conftest import rooms_db  # noqa: F401
from robothor.rooms.tests.staff import staff_db  # noqa: F401
from robothor.rooms.tests.test_member_approval import (  # noqa: F401
    actor,
    db,
    new_task,
    run,
    task_room,
)

pytestmark = pytest.mark.integration

ASSISTANT = "assistant@example.com"
TO = ["carol.client@example.org", "dave.client@example.org"]
CC = ["erin.client@example.org"]


@pytest.fixture
def mail(db, monkeypatch):
    """A fake mail transport, the assistant mailbox configured, and cleanup."""
    from robothor.rooms import outbound

    monkeypatch.setenv("ROBOTHOR_AI_EMAIL", ASSISTANT)
    sent: list[dict[str, Any]] = []
    state: dict[str, Any] = {"fail": None}
    lock = threading.Lock()

    def send_raw(tenant_id: str, raw: str) -> dict[str, Any]:
        if state["fail"] is not None:
            raise state["fail"]
        with lock:
            sent.append({"tenant": tenant_id, "raw": raw})
            return {"id": f"msg-{len(sent)}", "threadId": f"thread-{len(sent)}"}

    monkeypatch.setattr(outbound, "send_raw", send_raw)
    db.sent, db.mail_state = sent, state
    yield db
    for table in (
        "message_participant",
        "message",
        "message_thread",
        "contact_identifiers",
        "crm_people",
        "crm_companies",
    ):
        db.cur.execute(
            f"DELETE FROM {table} WHERE tenant_id = ANY(%s)",  # noqa: S608 - constants only
            ([db.tenant, db.other],),
        )


def bobs_room(db, **kw):
    return task_room(db, caller=db.bob, assignee=db.bob, access=kw.pop("access", "shared"))


def bobs_turn(db, room) -> str:
    return run(db, trigger="webchat", detail=f"webchat:{room.session_key}", user=db.bob)


def propose(db, room, run_id, **overrides):
    from robothor.rooms import outbound

    args = {"to": TO, "cc": CC, "subject": "Renewal follow-up", "body": "Hello,\nShall we renew?"}
    args.update(overrides)
    return outbound.propose_email(actor(db, "bob"), room.id, run_id, **args)


def approved(db, room):
    from robothor.rooms import approvals

    proposed = propose(db, room, bobs_turn(db, room))
    approvals.decide_member_action(actor(db, "bob"), proposed.action_id, approved=True)
    return proposed


def status(db, action_id: str) -> str:
    db.cur.execute("SELECT status FROM operation_actions WHERE id = %s", (action_id,))
    return db.cur.fetchone()[0]


def notes(db, room) -> list[dict[str, Any]]:
    db.cur.execute(
        "SELECT cm.id, cm.message FROM chat_messages cm JOIN chat_sessions s "
        "ON s.id = cm.session_id WHERE s.tenant_id = %s AND s.session_key = %s ORDER BY cm.id",
        (db.tenant, room.session_key),
    )
    return [
        {"id": r[0], **r[1]} for r in db.cur.fetchall() if r[1].get("kind") == "room_email_receipt"
    ]


def task_status(db, task_id: str) -> tuple[str, bool]:
    """``(status, the resolution names the sent email)``."""
    db.cur.execute("SELECT status, resolution FROM crm_tasks WHERE id = %s", (task_id,))
    status, resolution = db.cur.fetchone()
    return status, "Renewal follow-up" in (resolution or "")


def parsed(raw: str) -> email.message.EmailMessage:
    import base64

    return email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)


# ─── the sender seam ─────────────────────────────────────────────────────


def test_the_sender_is_the_assistant_mailbox_replying_to_the_member(mail):
    from robothor.rooms import outbound

    sender = outbound.sender_for(mail.tenant, mail.bob)

    assert sender.address == ASSISTANT
    assert sender.reply_to == "bob@example.com"
    assert (sender.on_behalf_of.user_id, sender.on_behalf_of.display_name) == (mail.bob, "Bob")


def test_with_no_assistant_mailbox_nothing_can_be_proposed(mail, monkeypatch):
    from robothor.rooms import outbound

    monkeypatch.setattr(outbound, "_assistant_mailbox", lambda tenant_id: "")
    room = bobs_room(mail)

    with pytest.raises(outbound.EmailRefused, match="mailbox"):
        propose(mail, room, bobs_turn(mail, room))


def test_the_proposal_and_the_executor_both_ask_the_seam(mail, monkeypatch):
    from robothor.rooms import outbound

    room = bobs_room(mail)
    real = outbound.sender_for
    asked: list[tuple[str, str]] = []

    def seam(tenant_id, user_id):
        asked.append((tenant_id, user_id))
        return real(tenant_id, user_id)

    monkeypatch.setattr(outbound, "sender_for", seam)
    proposed = approved(mail, room)
    outbound.deliver(mail.tenant, proposed.action_id)

    assert asked == [(mail.tenant, mail.bob), (mail.tenant, mail.bob)]


# ─── E3: the whole flow ──────────────────────────────────────────────────


def test_a_members_approved_email_is_sent_once_with_a_receipt_in_the_workspace(mail):
    from robothor.crm import dal as crm_dal
    from robothor.operations.store import Operations
    from robothor.rooms import approvals, outbound

    room = bobs_room(mail)
    proposed = propose(mail, room, bobs_turn(mail, room))

    assert proposed.payload == {
        "version": 1,
        "sender": ASSISTANT,
        "reply_to": "bob@example.com",
        "recipient": TO,
        "cc": CC,
        "subject": "Renewal follow-up",
        "body": "Hello,\nShall we renew?",
        "on_behalf_of": {"user_id": mail.bob, "display_name": "Bob"},
        "room_id": room.id,
        "task_id": room.task_id,
    }
    assert status(mail, proposed.action_id) == "review"
    assert mail.sent == [], "proposing sends nothing"
    [row] = approvals.list_member_actions(actor(mail, "bob"))
    assert row["kind"] == "room.email" and row["payload"] == proposed.payload

    approvals.decide_member_action(actor(mail, "bob"), proposed.action_id, approved=True)
    assert outbound.deliver(mail.tenant, proposed.action_id) == "sent"

    [sent] = mail.sent
    message = parsed(sent["raw"])
    assert message["From"] == ASSISTANT
    assert message["Reply-To"] == "bob@example.com"
    assert message["To"] == ", ".join(TO)
    assert message["Cc"] == ", ".join(CC)
    assert message["Subject"] == "Renewal follow-up"
    assert message.get_content().replace("\r\n", "\n").strip() == "Hello,\nShall we renew?"
    action = Operations(mail.tenant).get_action(proposed.action_id)
    assert action["status"] == "completed"
    assert action["receipt"]["id"] == "msg-1"

    [note] = notes(mail, room)
    receipt = note["receipt"]
    assert note["role"] == "assistant"
    assert receipt["status"] == "sent"
    assert receipt["action_id"] == proposed.action_id
    assert receipt["from"] == ASSISTANT and receipt["reply_to"] == "bob@example.com"
    assert receipt["to"] == TO and receipt["cc"] == CC
    assert receipt["subject"] == "Renewal follow-up"
    assert receipt["approved_by"] == {"user_id": mail.bob, "display_name": "Bob"}
    assert receipt["message_id"] == "msg-1" and receipt["sent_at"]
    for part in (ASSISTANT, TO[0], "Bob", "Renewal follow-up"):
        assert part in note["content"]
    events = [p for s, t, p in mail.events if t == "room.message"]
    assert {"room_id": room.id, "tenant_id": mail.tenant, "message_id": note["id"]} in events

    # Story E3: the email the task was for is sent, so the task is done.
    assert task_status(mail, room.task_id) == ("DONE", True)
    events = [p for s, t, p in mail.events if t == "room.task"]
    assert {"room_id": room.id, "tenant_id": mail.tenant, "task_id": room.task_id} in events
    del crm_dal


def test_delivering_again_sends_nothing_more(mail):
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)

    assert outbound.deliver(mail.tenant, proposed.action_id) == "sent"
    assert outbound.deliver(mail.tenant, proposed.action_id) == "skipped"
    assert outbound.sweep(mail.tenant) >= 0

    assert len(mail.sent) == 1
    assert len(notes(mail, room)) == 1


def _known(db, tenant: str, address: str) -> str:
    person = str(uuid.uuid4())
    db.cur.execute(
        "INSERT INTO crm_people (id, tenant_id, first_name, email) VALUES (%s, %s, 'Known', %s)",
        (person, tenant, address),
    )
    return person


def _history(db, person: str) -> list[tuple[Any, ...]]:
    db.cur.execute(
        "SELECT activity_type, direction, title, snippet, metadata FROM timeline_activity "
        "WHERE person_id = %s",
        (person,),
    )
    return db.cur.fetchall()


def test_a_sent_email_is_in_the_history_of_each_known_recipient_once(mail):
    from robothor.rooms import outbound

    carol, dave = _known(mail, mail.tenant, TO[0]), _known(mail, mail.tenant, TO[1].upper())
    elsewhere = _known(mail, mail.other, CC[0])
    room = bobs_room(mail)
    proposed = approved(mail, room)
    assert _history(mail, carol) == [], "approved is not sent"

    assert outbound.deliver(mail.tenant, proposed.action_id) == "sent"
    outbound.deliver(mail.tenant, proposed.action_id)
    outbound.sweep(mail.tenant)

    row = ("email", "outbound", "Approved by Bob", None, {"room_id": room.id})
    assert [_history(mail, p) for p in (carol, dave, elsewhere)] == [[row], [row], []]


def test_no_reader_of_a_person_learns_what_a_workspace_email_said(mail):
    """More people may open the person than the workspace it was written in."""
    import asyncio
    import json
    from types import SimpleNamespace

    from robothor.crm import dal as crm_dal
    from robothor.crm.records import get_company_timeline
    from robothor.engine.tools.handlers import crm as tools
    from robothor.rooms import outbound
    from robothor.workspace.ingest.crm import dal_interaction_logger, interaction_payload

    carol, company = _known(mail, mail.tenant, TO[0]), str(uuid.uuid4())
    mail.cur.execute(
        "INSERT INTO crm_companies (id, tenant_id, name) VALUES (%s, %s, 'Acme')",
        (company, mail.tenant),
    )
    mail.cur.execute("UPDATE crm_people SET company_id = %s WHERE id = %s", (company, carol))
    proposed = approved(mail, bobs_room(mail))
    outbound.deliver(mail.tenant, proposed.action_id)
    # Mailbox sync meets the copy in the assistant's own mailbox. It files mail
    # under who sent it, so the recipient gets no second row and no subject.
    entry = {"from": f"Assistant <{ASSISTANT}>", "subject": "Renewal follow-up"}
    asyncio.run(dal_interaction_logger(mail.tenant)(interaction_payload(entry)))

    t = mail.tenant
    ctx = SimpleNamespace(
        tenant_id=t, user_id=mail.carol, user_role="member", agent_id="main", identity=None,
        run_id=None, accessible_tenant_ids=(), scope=None,
    )  # fmt: skip
    ask = {"id": carol}
    read = {
        "history": crm_dal.get_person_timeline(carol, contact_only=True, tenant_id=t),
        "company": get_company_timeline(company, contact_only=True, tenant_id=t),
        "summary": crm_dal.get_person_summary(carol, tenant_id=t, contact_only=True),
        "messages": crm_dal.get_person_messages(carol, contact_only=True, tenant_id=t),
        "all": crm_dal.get_contact_360(carol, tenant_id=t),
        "tool 360": asyncio.run(tools.HANDLERS["get_contact_360"](ask, ctx)),
        "tool messages": asyncio.run(tools.HANDLERS["list_contact_messages"](ask, ctx)),
    }
    assert [r["title"] for r in read["history"]] == ["Approved by Bob"]
    assert [r["title"] for r in read["company"]] == ["Approved by Bob"]
    assert read["summary"]["counts"] == {"email": 1}
    assert read["tool 360"]["summary"]["counts"] == {"email": 1}
    assert read["messages"] == []
    for reader, answer in read.items():
        text = json.dumps(answer, default=str)
        assert "Renewal" not in text and "Shall we renew" not in text, reader


def test_history_that_was_not_written_is_written_by_the_sweep(mail, monkeypatch):
    """The engine stopped after the send and before its receipt."""
    from robothor.rooms import outbound

    carol = _known(mail, mail.tenant, TO[0])
    proposed = approved(mail, bobs_room(mail))
    with monkeypatch.context() as stopped:
        stopped.setattr(outbound, "_note", lambda *a, **k: None)
        assert outbound.deliver(mail.tenant, proposed.action_id) == "sent"
    assert _history(mail, carol) == []
    outbound.sweep(mail.tenant)
    outbound.sweep(mail.tenant)
    assert len(_history(mail, carol)) == 1


def test_an_email_that_failed_is_in_nobodys_history(mail):
    from robothor.rooms import outbound

    carol = _known(mail, mail.tenant, TO[0])
    proposed = approved(mail, bobs_room(mail))
    mail.mail_state["fail"] = RuntimeError("no route")
    assert outbound.deliver(mail.tenant, proposed.action_id) == "failed"
    assert _history(mail, carol) == []


def test_concurrent_executors_send_once(mail):
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    barrier = threading.Barrier(4)
    outcomes: list[str] = []

    def go():
        barrier.wait()
        outcomes.append(outbound.deliver(mail.tenant, proposed.action_id))

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(outcomes) == ["sent", "skipped", "skipped", "skipped"]
    assert len(mail.sent) == 1


def test_an_executor_that_died_mid_send_is_never_retried(mail):
    """A restart finds the claimed action's lease expired: it becomes ``unknown``,
    is never sent again, and the member is told it could not be confirmed."""
    from robothor.operations.store import Operations
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    assert Operations(mail.tenant).claim_action_by_id(proposed.action_id) is not None
    mail.cur.execute(
        "UPDATE operation_actions SET lease_until = now() - interval '1 minute' WHERE id = %s",
        (proposed.action_id,),
    )

    outbound.sweep(mail.tenant)
    outbound.sweep(mail.tenant)

    assert mail.sent == []
    assert status(mail, proposed.action_id) == "unknown"
    [note] = notes(mail, room)
    assert note["receipt"]["status"] == "uncertain"


def test_a_sweep_delivers_an_approval_whose_event_was_lost(mail):
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)

    outbound.sweep(mail.tenant)

    assert len(mail.sent) == 1
    assert status(mail, proposed.action_id) == "completed"


def test_a_rejected_email_is_never_sent_and_the_workspace_is_told(mail):
    from robothor.rooms import approvals, outbound

    room = bobs_room(mail)
    proposed = propose(mail, room, bobs_turn(mail, room))
    approvals.decide_member_action(actor(mail, "bob"), proposed.action_id, approved=False)

    assert outbound.deliver(mail.tenant, proposed.action_id) == "skipped"
    outbound.sweep(mail.tenant)
    outbound.sweep(mail.tenant)

    assert mail.sent == []
    [note] = notes(mail, room)
    assert note["receipt"]["status"] == "rejected"
    assert note["receipt"]["approved_by"] is None
    assert note["receipt"]["decided_by"] == {"user_id": mail.bob, "display_name": "Bob"}


def test_an_expired_email_is_never_sent_and_the_workspace_is_told(mail):
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = propose(mail, room, bobs_turn(mail, room))
    mail.cur.execute(
        "UPDATE operation_actions SET expires_at = now() - interval '1 minute' WHERE id = %s",
        (proposed.action_id,),
    )

    outbound.sweep(mail.tenant)
    outbound.sweep(mail.tenant)

    assert mail.sent == []
    [note] = notes(mail, room)
    assert note["receipt"]["status"] == "expired"


def test_a_payload_altered_after_approval_is_refused_at_claim(mail):
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    mail.cur.execute(
        'UPDATE operation_actions SET payload = payload || \'{"recipient": ["eve@example.com"]}\' '
        "WHERE id = %s",
        (proposed.action_id,),
    )

    assert outbound.deliver(mail.tenant, proposed.action_id) == "refused"
    assert status(mail, proposed.action_id) == "cancelled", "it leaves approved for good"
    assert outbound.deliver(mail.tenant, proposed.action_id) == "skipped"
    outbound.sweep(mail.tenant)

    assert mail.sent == []
    [note] = notes(mail, room)
    assert note["receipt"]["status"] == "not_sent"
    assert "changed" in note["receipt"]["error"]
    mail.cur.execute(
        "SELECT actor FROM operation_audit WHERE entity_id = %s AND event = 'action.cancelled'",
        (proposed.action_id,),
    )
    assert [r[0] for r in mail.cur.fetchall()] == ["system"]


def test_an_approval_that_expires_before_delivery_is_settled_with_a_receipt(mail):
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    mail.cur.execute(
        "UPDATE operation_actions SET expires_at = now() - interval '1 minute' WHERE id = %s",
        (proposed.action_id,),
    )

    outbound.sweep(mail.tenant)
    outbound.sweep(mail.tenant)

    assert mail.sent == []
    assert status(mail, proposed.action_id) == "cancelled"
    [note] = notes(mail, room)
    assert note["receipt"]["status"] == "not_sent"
    assert "expired" in note["receipt"]["error"]


def test_a_receipt_read_under_the_wrong_scope_is_not_recorded_as_written(mail, monkeypatch):
    """A room read that was not bound to the action's tenant proves nothing:
    the receipt stays owed and the next sweep posts it."""
    from robothor.rooms import dal, outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    real, scope = dal.get_room, outbound.effective_tenant
    monkeypatch.setattr(dal, "get_room", lambda tenant_id, room_id: None)
    monkeypatch.setattr(outbound, "effective_tenant", lambda: "some-other-tenant")

    assert outbound.deliver(mail.tenant, proposed.action_id) == "sent"
    assert notes(mail, room) == []
    assert _noted(mail, proposed.action_id) == []

    monkeypatch.setattr(dal, "get_room", real)
    monkeypatch.setattr(outbound, "effective_tenant", scope)
    outbound.sweep(mail.tenant)
    [note] = notes(mail, room)
    assert note["receipt"]["status"] == "sent"
    assert len(mail.sent) == 1


def _noted(db, action_id: str) -> list[dict[str, Any]]:
    db.cur.execute(
        "SELECT detail FROM operation_audit WHERE entity_id = %s AND event = 'room.email.noted'",
        (action_id,),
    )
    return [r[0] for r in db.cur.fetchall()]


def test_a_workspace_that_is_really_gone_settles_its_receipt_once(mail, caplog):
    """After a tenant move the rooms leave and the ledger stays: on a healthy
    scoped read a missing workspace is terminal, logged once and settled, so
    the sweep stops owing the receipt."""
    import logging

    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = propose(mail, room, bobs_turn(mail, room))
    mail.cur.execute(
        "UPDATE operation_actions SET expires_at = now() - interval '1 minute' WHERE id = %s",
        (proposed.action_id,),
    )
    mail.cur.execute("DELETE FROM rooms WHERE id = %s", (room.id,))

    with caplog.at_level(logging.WARNING, logger="robothor.rooms.outbound"):
        outbound.sweep(mail.tenant)
        outbound.sweep(mail.tenant)
        outbound.sweep(mail.tenant)

    assert _noted(mail, proposed.action_id) == [
        {"message_id": None, "reason": "workspace not found"}
    ]
    warnings = [r for r in caplog.records if "workspace was not found" in r.getMessage()]
    assert len(warnings) == 1


def test_another_tenants_engine_leaves_the_email_alone(mail):
    """One engine per tenant on one Redis: an engine that reads another
    tenant's approval event, or sweeps, never touches that tenant's email."""
    from types import SimpleNamespace

    from robothor.engine import room_outbound
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    theirs = SimpleNamespace(tenant_id=mail.other, event_group="engine-other")

    room_outbound.on_approved(
        {
            "tenant_id": mail.tenant,
            "payload": {
                "action_id": proposed.action_id,
                "kind": "room.email",
                "tenant_id": mail.tenant,
            },  # fmt: skip
        },
        theirs,
    )
    outbound.sweep(mail.other)

    assert mail.sent == []
    assert status(mail, proposed.action_id) == "approved"
    assert notes(mail, room) == []


def test_a_second_approval_changes_nothing(mail):
    from robothor.operations.store import Conflict
    from robothor.rooms import approvals, outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    with pytest.raises(Conflict):
        approvals.decide_member_action(actor(mail, "bob"), proposed.action_id, approved=True)
    outbound.deliver(mail.tenant, proposed.action_id)

    assert len(mail.sent) == 1


def test_a_failed_send_is_recorded_and_not_retried(mail):
    from robothor.operations.store import Operations
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    mail.mail_state["fail"] = RuntimeError("mail provider said no")

    assert outbound.deliver(mail.tenant, proposed.action_id) == "failed"
    mail.mail_state["fail"] = None
    outbound.sweep(mail.tenant)

    assert mail.sent == []
    action = Operations(mail.tenant).get_action(proposed.action_id)
    assert action["status"] == "failed"
    [note] = notes(mail, room)
    assert note["receipt"]["status"] == "failed"
    assert "mail provider said no" in note["receipt"]["error"]


def test_a_provider_answer_without_a_message_id_is_uncertain(mail, monkeypatch):
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    monkeypatch.setattr(outbound, "send_raw", lambda tenant_id, raw: {"error": "quota"})

    assert outbound.deliver(mail.tenant, proposed.action_id) == "failed"
    [note] = notes(mail, room)
    assert note["receipt"]["status"] == "failed"


def test_a_changed_sending_mailbox_sends_nothing(mail, monkeypatch):
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    monkeypatch.setenv("ROBOTHOR_AI_EMAIL", "other-assistant@example.com")

    assert outbound.deliver(mail.tenant, proposed.action_id) == "failed"
    assert mail.sent == []


# ─── do not contact ──────────────────────────────────────────────────────


def _opt_out(db, address: str) -> None:
    db.cur.execute(
        "INSERT INTO crm_people (id, tenant_id, first_name, email, do_not_contact) "
        "VALUES (%s, %s, 'Opted', %s, TRUE)",
        (str(uuid.uuid4()), db.tenant, address),
    )


def test_an_opted_out_recipient_is_refused_at_proposal(mail):
    from robothor.rooms import outbound

    _opt_out(mail, CC[0])
    room = bobs_room(mail)

    with pytest.raises(outbound.EmailRefused, match="opted out"):
        propose(mail, room, bobs_turn(mail, room))
    mail.cur.execute("SELECT COUNT(*) FROM operation_actions WHERE tenant_id = %s", (mail.tenant,))
    assert mail.cur.fetchone()[0] == 0


def test_an_opt_out_after_approval_is_honoured_at_execution(mail):
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    _opt_out(mail, TO[1])

    assert outbound.deliver(mail.tenant, proposed.action_id) == "refused"

    assert mail.sent == []
    assert status(mail, proposed.action_id) == "cancelled"
    [note] = notes(mail, room)
    assert note["receipt"]["status"] == "not_sent"
    assert "opted out" in note["receipt"]["error"]


# ─── every refusal of the proposal ───────────────────────────────────────


def _no_action(db) -> None:
    db.cur.execute("SELECT COUNT(*) FROM operation_actions WHERE tenant_id = %s", (db.tenant,))
    assert db.cur.fetchone()[0] == 0


@pytest.mark.parametrize("kind", ["report", "agent"])
def test_refused_outside_a_task_workspace(mail, kind):
    from robothor.operations.store import NotPermitted
    from robothor.rooms import dal

    room = dal.create_room(mail.tenant, kind=kind, title="R", agent_id="main", created_by=mail.bob)
    with pytest.raises(NotPermitted):
        propose(mail, room, bobs_turn(mail, room))
    _no_action(mail)


@pytest.mark.parametrize(
    "how",
    ["scheduled", "sub_agent", "nested", "someone_elses", "other_room", "plan_exec", "unknown"],
)
def test_refused_outside_the_members_own_interactive_turn_there(mail, how):
    from robothor.operations.store import NotPermitted

    room = bobs_room(mail)
    top = bobs_turn(mail, room)
    other = bobs_room(mail)
    run_id = {
        "scheduled": lambda: run(mail, trigger="cron", detail=f"room:{room.id}"),
        "sub_agent": lambda: run(
            mail, trigger="sub_agent", detail=f"webchat:{room.session_key}", user=mail.bob
        ),
        "nested": lambda: _child(mail, top, room),
        "someone_elses": lambda: run(
            mail, trigger="webchat", detail=f"webchat:{room.session_key}", user=mail.alice
        ),
        "other_room": lambda: bobs_turn(mail, other),
        "plan_exec": lambda: run(
            mail, trigger="webchat", detail=f"plan-exec:{room.session_key}", user=mail.bob
        ),
        "unknown": lambda: str(uuid.uuid4()),
    }[how]()

    with pytest.raises(NotPermitted):
        propose(mail, room, run_id)
    _no_action(mail)


def _child(db, parent: str, room) -> str:
    child = run(db, trigger="webchat", detail=f"webchat:{room.session_key}", user=db.bob)
    db.cur.execute("UPDATE agent_runs SET parent_run_id = %s WHERE id = %s", (parent, child))
    return child


@pytest.mark.parametrize("assignee", ["nobody", "someone_else"])
def test_refused_unless_the_task_is_assigned_to_the_member(mail, assignee):
    from robothor.operations.store import NotPermitted

    who = None if assignee == "nobody" else mail.carol
    room = task_room(mail, caller=mail.bob, assignee=who, access="shared")

    with pytest.raises(NotPermitted):
        propose(mail, room, bobs_turn(mail, room))
    _no_action(mail)


@pytest.mark.parametrize("change", ["done", "resolved", "removed", "archived", "viewer"])
def test_refused_when_the_task_or_access_is_gone(mail, change):
    from robothor.operations.store import NotPermitted
    from robothor.rooms import dal

    room = bobs_room(mail)
    turn = bobs_turn(mail, room)
    if change == "done":
        mail.cur.execute("UPDATE crm_tasks SET status = 'DONE' WHERE id = %s", (room.task_id,))
    elif change == "resolved":
        mail.cur.execute("UPDATE crm_tasks SET resolved_at = now() WHERE id = %s", (room.task_id,))
    elif change == "removed":
        dal.remove_member(mail.tenant, room.id, mail.bob, removed_by=mail.dana)
    elif change == "archived":
        dal.archive_room(mail.tenant, room.id)
    else:
        mail.cur.execute("UPDATE user_accounts SET role = 'viewer' WHERE id = %s", (mail.bob,))

    with pytest.raises(NotPermitted):
        propose(mail, room, turn)
    _no_action(mail)


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"to": []}, "recipient"),
        ({"to": ["not-an-address"]}, "address"),
        ({"to": ["Carol <carol@example.org>"]}, "address"),
        ({"cc": ["bad@"]}, "address"),
        ({"to": ["a@example.org\nBcc: x@example.org"]}, "address"),
        ({"subject": ""}, "subject"),
        ({"subject": "Hi\nBcc: x@example.org"}, "subject"),
        ({"body": ""}, "body"),
        ({"attachments": [{"name": "a.pdf"}]}, "attachment"),
    ],
)
def test_malformed_drafts_are_refused(mail, overrides, needle):
    from robothor.rooms import outbound

    room = bobs_room(mail)
    with pytest.raises(outbound.EmailRefused, match=needle):
        propose(mail, room, bobs_turn(mail, room), **overrides)
    _no_action(mail)


def test_many_recipients_are_not_capped(mail):
    room = bobs_room(mail)
    many = [f"client{i}@example.org" for i in range(150)]

    proposed = propose(mail, room, bobs_turn(mail, room), to=many)

    assert proposed.payload["recipient"] == many


def test_a_proposal_can_only_be_approved_by_the_member_rule_or_an_operator(mail):
    """A member never sends without approving: a proposal stays in review until
    decided, and the executor sends only approved rows."""
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = propose(mail, room, bobs_turn(mail, room))

    assert outbound.deliver(mail.tenant, proposed.action_id) == "skipped"
    outbound.sweep(mail.tenant)
    assert mail.sent == []
    assert status(mail, proposed.action_id) == "review"


def test_alices_proposal_in_her_task_cannot_be_approved_by_bob(mail):
    from robothor.operations.store import NotPermitted
    from robothor.rooms import approvals, outbound

    room = task_room(mail, caller=mail.alice, assignee=mail.alice, access="shared")
    dal_run = run(mail, trigger="webchat", detail=f"webchat:{room.session_key}", user=mail.alice)
    proposed = outbound.propose_email(
        actor(mail, "alice"), room.id, dal_run, to=TO, cc=[], subject="Hi", body="Hello"
    )

    with pytest.raises(NotPermitted):
        approvals.decide_member_action(actor(mail, "bob"), proposed.action_id, approved=True)
    assert outbound.deliver(mail.tenant, proposed.action_id) == "skipped"
    assert mail.sent == []


# ─── the task the email was for ──────────────────────────────────────────


def test_a_sent_email_completes_its_task_once(mail):
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    assert outbound.deliver(mail.tenant, proposed.action_id) == "sent"
    outbound.sweep(mail.tenant)
    outbound.deliver(mail.tenant, proposed.action_id)

    assert task_status(mail, room.task_id) == ("DONE", True)
    mail.cur.execute(
        "SELECT count(*) FROM crm_task_history WHERE task_id = %s AND to_status = 'DONE'",
        (room.task_id,),
    )
    assert mail.cur.fetchone()[0] == 1


@pytest.mark.parametrize("outcome", ["rejected", "failed", "uncertain", "expired"])
def test_an_email_that_was_not_sent_leaves_its_task_open(mail, monkeypatch, outcome):
    from robothor.rooms import approvals, outbound

    room = bobs_room(mail)
    before = task_status(mail, room.task_id)[0]
    proposed = propose(mail, room, bobs_turn(mail, room))
    if outcome == "rejected":
        approvals.decide_member_action(actor(mail, "bob"), proposed.action_id, approved=False)
    elif outcome == "expired":
        mail.cur.execute(
            "UPDATE operation_actions SET expires_at = now() - interval '1 minute' WHERE id = %s",
            (proposed.action_id,),
        )
    else:
        approvals.decide_member_action(actor(mail, "bob"), proposed.action_id, approved=True)
        if outcome == "failed":
            mail.mail_state["fail"] = RuntimeError("mail provider said no")
            outbound.deliver(mail.tenant, proposed.action_id)
        else:  # an executor died mid-send: its lease ran out
            from robothor.operations.store import Operations

            assert Operations(mail.tenant).claim_action_by_id(proposed.action_id) is not None
            mail.cur.execute(
                "UPDATE operation_actions SET lease_until = now() - interval '1 minute' "
                "WHERE id = %s",
                (proposed.action_id,),
            )
    outbound.sweep(mail.tenant)

    [note] = notes(mail, room)
    assert note["receipt"]["status"] == outcome
    assert task_status(mail, room.task_id)[0] == before != "DONE"


def _done_transitions(db, task_id: str) -> int:
    db.cur.execute(
        "SELECT count(*) FROM crm_task_history WHERE task_id = %s AND to_status = 'DONE'",
        (task_id,),
    )
    return int(db.cur.fetchone()[0])


def _last_message_id(db, room) -> int | None:
    db.cur.execute("SELECT last_message_id FROM rooms WHERE id = %s", (room.id,))
    return db.cur.fetchone()[0]


def test_a_completion_that_fails_still_shows_the_receipt_live_and_is_retried(mail, monkeypatch):
    """An error while completing the task never holds back the receipt's
    activity mark or its live publish; the next sweep completes the task."""
    from robothor.crm import dal as crm_dal
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    real_get_task = crm_dal.get_task

    def unavailable(*a, **k):
        raise RuntimeError("the task store is down")

    monkeypatch.setattr(crm_dal, "get_task", unavailable)
    assert outbound.deliver(mail.tenant, proposed.action_id) == "sent"

    [note] = notes(mail, room)
    assert _last_message_id(mail, room) == note["id"]
    published = [p for s, t, p in mail.events if t == "room.message"]
    assert {"room_id": room.id, "tenant_id": mail.tenant, "message_id": note["id"]} in published
    assert task_status(mail, room.task_id)[0] != "DONE"

    monkeypatch.setattr(crm_dal, "get_task", real_get_task)
    outbound.sweep(mail.tenant)
    assert task_status(mail, room.task_id) == ("DONE", True)
    outbound.sweep(mail.tenant)
    assert _done_transitions(mail, room.task_id) == 1
    assert len(notes(mail, room)) == 1


class _Crash(BaseException):
    """The process stopping: nothing in the engine catches it."""


def test_a_crash_after_the_receipt_is_finished_by_the_sweep_once(mail, monkeypatch):
    """The process dies after the receipt is committed and before the task is
    completed: the sweep completes it, exactly once, however often it runs."""
    from robothor.crm import dal as crm_dal
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    real_get_task = crm_dal.get_task

    def crash(*a, **k):
        raise _Crash()

    monkeypatch.setattr(crm_dal, "get_task", crash)
    with pytest.raises(_Crash):
        outbound.deliver(mail.tenant, proposed.action_id)
    assert len(notes(mail, room)) == 1  # the receipt was committed
    assert task_status(mail, room.task_id)[0] != "DONE"

    monkeypatch.setattr(crm_dal, "get_task", real_get_task)
    outbound.sweep(mail.tenant)
    outbound.sweep(mail.tenant)
    assert task_status(mail, room.task_id) == ("DONE", True)
    assert _done_transitions(mail, room.task_id) == 1
    assert len(mail.sent) == 1


def test_a_crash_after_the_task_is_done_does_not_complete_it_twice(mail, monkeypatch):
    """The task is moved to DONE and the process dies before that is recorded:
    the sweep finds the task done and records it, with no second transition."""
    from robothor.crm import dal as crm_dal
    from robothor.rooms import outbound

    room = bobs_room(mail)
    proposed = approved(mail, room)
    real_update = crm_dal.update_task

    def update_then_crash(*a, **k):
        result = real_update(*a, **k)
        if k.get("status") == "DONE":
            raise _Crash()
        return result

    monkeypatch.setattr(crm_dal, "update_task", update_then_crash)
    with pytest.raises(_Crash):
        outbound.deliver(mail.tenant, proposed.action_id)
    assert task_status(mail, room.task_id)[0] == "DONE"

    monkeypatch.setattr(crm_dal, "update_task", real_update)
    outbound.sweep(mail.tenant)
    outbound.sweep(mail.tenant)
    assert _done_transitions(mail, room.task_id) == 1
