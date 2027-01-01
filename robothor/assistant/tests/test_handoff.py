"""Giving a job from a private chat to an agent, on a real Postgres.

The agent is given the words on the page and nothing that leads to the chat.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from robothor.assistant import handoff, store
from robothor.assistant.errors import AssistantInvalid, AssistantNotFound, AssistantUnavailable
from robothor.crm import dal
from robothor.db.connection import get_connection, tenant_scope
from robothor.tenancy.move_workload import UNTOUCHED_TABLES

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[3]
SECRET = "the words of the chat"
JOB = "Chase order 1042.\nAsk when it ships."


@pytest.fixture
def told(monkeypatch) -> list[dict[str, Any]]:
    """Every event published, as the bus was given it."""
    seen: list[dict[str, Any]] = []

    def publish(stream: str, event_type: str, payload: dict[str, Any], **about: Any) -> str:
        seen.append({"stream": stream, "type": event_type, "payload": payload, **about})
        return "1-0"

    monkeypatch.setattr("robothor.events.bus.publish", publish)
    return seen


@pytest.fixture
def chat(ours, told) -> dict[str, Any]:
    from robothor.assistant.keys import assistant_session_key
    from robothor.engine import chat_store

    made = store.create_chat(ours.actor("member"), title=SECRET)
    key = assistant_session_key(made["id"])
    chat_store.save_message(key, "user", SECRET, channel="webchat", tenant_id=ours.tenant)
    return made


def send(actor, chat, **over: Any) -> dict[str, Any]:
    job = {"agent_id": "shipping", "agent_name": "Shipping agent", "text": JOB, **over}
    return handoff.hand_off(actor, chat["id"], **job)


def said(ours, chat) -> list[dict[str, Any]]:
    return store.list_messages(ours.actor("member"), chat["id"])["messages"]


def tasks(db_conn, tenant: str) -> list[tuple[Any, ...]]:
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT id::text, title, body, assigned_to_agent, created_by_agent FROM crm_tasks "
            "WHERE tenant_id = %s AND 'handoff' = ANY(tags) AND deleted_at IS NULL",
            (tenant,),
        )
        return cur.fetchall()


def finish(ours, task_id: str, resolution: str) -> None:
    dal.update_task(task_id, status="IN_PROGRESS", tenant_id=ours.tenant)
    assert dal.resolve_task(task_id, resolution, agent_id="shipping", tenant_id=ours.tenant) is True


def test_the_migration_is_registered() -> None:
    manifest = (REPO / "robothor" / "migrations" / "manifest.txt").read_text().split()
    assert "crm/219_assistant_handoffs.sql" in manifest
    assert "person" in UNTOUCHED_TABLES["assistant_handoffs"]


def test_the_agent_gets_the_page_and_no_way_to_the_chat(ours, db_conn, told, chat) -> None:
    alice = ours.actor("member")
    sent = send(alice, chat)
    ((task_id, title, body, agent, by),) = tasks(db_conn, ours.tenant)
    assert (title, body, agent, by) == ("Chase order 1042.", JOB, "shipping", alice.user_id)

    everything = json.dumps([title, body, told])
    assert SECRET not in everything and chat["id"] not in everything
    (start,) = [e for e in told if e["type"] == "task.assigned"]
    assert start["payload"]["task_id"] == task_id and start["tenant_id"] == ours.tenant

    assert sent == {
        "kind": "handoff",
        "id": sent["id"],
        "title": "For Shipping agent",
        "agentId": "shipping",
        "text": JOB,
        "files": [],
        "status": "sent",
        "taskId": task_id,
    }


def test_the_chat_keeps_what_was_sent_and_a_way_to_the_work(ours, db_conn, chat) -> None:
    sent = send(ours.actor("member"), chat)
    last = said(ours, chat)[-1]
    assert last["role"] == "assistant" and last["items"] == [sent]
    assert f"/?v=work&tab=tasks&task={sent['taskId']}" in last["content"]


def test_a_key_in_the_job_is_masked_as_it_is_in_the_chat(ours, db_conn, chat) -> None:
    key = "sk-" + "ant-api03-" + "a1B2" * 20
    sent = send(ours.actor("member"), chat, text=f"Use {key} to log in")
    assert key not in sent["text"]
    assert key not in json.dumps([tasks(db_conn, ours.tenant), said(ours, chat)], default=str)


@pytest.mark.parametrize("who", ["owner", "admin", "user", "viewer", "service"])
def test_nobody_else_sends_from_the_chat(ours, db_conn, told, chat, who) -> None:
    from dataclasses import replace

    other = replace(ours.actor("member"), is_service=True) if who == "service" else ours.actor(who)
    with pytest.raises(AssistantNotFound):
        send(other, chat)
    assert tasks(db_conn, ours.tenant) == [] and told == []


@pytest.mark.parametrize("text", ["", "  \n ", None, "x" * 20_001])
def test_a_job_has_words_and_an_end(ours, db_conn, chat, text) -> None:
    with pytest.raises(AssistantInvalid):
        send(ours.actor("member"), chat, text=text)
    assert tasks(db_conn, ours.tenant) == []


def test_the_same_hand_off_is_sent_once(ours, db_conn, told, chat) -> None:
    alice, name = ours.actor("member"), str(uuid.uuid4())
    first = send(alice, chat, handoff_id=name)
    again = send(alice, chat, handoff_id=name, text="Something else")
    assert first["id"] == name and again == first
    assert len(tasks(db_conn, ours.tenant)) == 1
    assert len([e for e in told if e["type"] == "task.assigned"]) == 1
    assert len(said(ours, chat)) == 2

    elsewhere = store.create_chat(alice)
    with pytest.raises(AssistantInvalid):
        send(alice, elsewhere, handoff_id=name)
    with pytest.raises(AssistantInvalid):
        send(alice, chat, handoff_id="own-handoff")


def test_a_job_that_cannot_be_started_is_not_left_lying(ours, db_conn, chat, monkeypatch) -> None:
    monkeypatch.setattr("robothor.events.bus.publish", lambda *a, **k: None)
    name = str(uuid.uuid4())
    with pytest.raises(AssistantUnavailable):
        send(ours.actor("member"), chat, handoff_id=name)
    assert tasks(db_conn, ours.tenant) == [] and len(said(ours, chat)) == 1
    monkeypatch.setattr("robothor.events.bus.publish", lambda *a, **k: "1-0")
    assert send(ours.actor("member"), chat, handoff_id=name)["status"] == "sent"


def test_the_answer_comes_back_to_the_chat_once(ours, db_conn, chat) -> None:
    sent = send(ours.actor("member"), chat)
    dal.update_task(sent["taskId"], status="IN_PROGRESS", tenant_id=ours.tenant)
    assert len(said(ours, chat)) == 2, "nothing is said while it is being worked on"
    finish(ours, sent["taskId"], "It ships on Friday.")
    last = said(ours, chat)[-1]
    assert last["role"] == "assistant" and last["kind"] == handoff.ANSWER
    assert "Shipping agent" in last["content"] and "It ships on Friday." in last["content"]
    assert sent["taskId"] in last["content"]

    handoff.task_changed(ours.tenant, sent["taskId"])
    assert len(said(ours, chat)) == 3


def test_the_answer_is_the_whole_of_what_the_agent_said(ours, db_conn, chat) -> None:
    """A task's resolution keeps the first 200 characters of it."""
    sent = send(ours.actor("member"), chat)
    answer = "It ships on Friday. " * 40
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO agent_runs (id, tenant_id, agent_id, trigger_type, status, task_id, "
            "output_text) VALUES (%s, %s, 'shipping', 'hook', 'completed', %s, %s)",
            (str(uuid.uuid4()), ours.tenant, sent["taskId"], answer),
        )
    finish(ours, sent["taskId"], f"Run completed: {answer[:200]}")
    assert answer.strip() in said(ours, chat)[-1]["content"]


def test_a_job_that_failed_and_one_that_was_deleted_are_said_too(ours, db_conn, chat) -> None:
    sent = send(ours.actor("member"), chat)
    handoff.could_not_finish(ours.tenant, sent["taskId"])
    assert "could not finish" in said(ours, chat)[-1]["content"]
    assert dal.delete_task(sent["taskId"], tenant_id=ours.tenant)
    assert "was deleted" in said(ours, chat)[-1]["content"]
    assert handoff.job_for(ours.tenant, sent["taskId"], "shipping") is None


def test_work_goes_on_when_the_chat_is_deleted(ours, db_conn, chat) -> None:
    sent = send(ours.actor("member"), chat)
    store.delete_chat(ours.actor("member"), chat["id"])
    assert handoff.job_for(ours.tenant, sent["taskId"], "shipping")
    finish(ours, sent["taskId"], "Done.")
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM chat_sessions WHERE session_key LIKE %s", (f"%{chat['id']}",)
        )
        assert cur.fetchone()[0] == 0


def test_only_a_job_that_was_handed_over_starts_its_agent(ours, firms, db_conn, chat) -> None:
    sent = send(ours.actor("member"), chat)
    job = handoff.job_for(ours.tenant, sent["taskId"], "shipping")
    assert job is not None and JOB in job
    assert SECRET not in job and chat["id"] not in job
    assert handoff.job_for(ours.tenant, sent["taskId"], "another") is None
    assert handoff.job_for(firms.theirs.tenant, sent["taskId"], "shipping") is None
    assert handoff.job_for(ours.tenant, ours.tasks["TODO"], "helper") is None
    assert handoff.job_for(ours.tenant, "not an id", "shipping") is None


def test_another_company_sees_no_hand_off(ours, firms, db_conn, chat) -> None:
    send(ours.actor("member"), chat)
    with tenant_scope(firms.theirs.tenant), get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM assistant_handoffs")
        assert cur.fetchone()[0] == 0
