"""Giving a job from a private chat to an agent, on a real Postgres.

The agent is given the words on the page and nothing that leads to the chat.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from robothor.assistant import files, handoff, store
from robothor.assistant.errors import AssistantInvalid, AssistantNotFound, AssistantUnavailable
from robothor.crm import dal
from robothor.db.connection import get_connection, tenant_scope
from robothor.tenancy.move_workload import UNTOUCHED_TABLES

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[3]
WORDS = "the words of the chat"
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

    made = store.create_chat(ours.actor("member"), title=WORDS)
    key = assistant_session_key(made["id"])
    chat_store.save_message(key, "user", WORDS, channel="webchat", tenant_id=ours.tenant)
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
    assert "crm/220_assistant_handoffs.sql" in manifest
    for table in ("assistant_handoffs", "assistant_handoff_files"):
        assert "person" in UNTOUCHED_TABLES[table]


def test_the_agent_gets_the_page_and_no_way_to_the_chat(ours, db_conn, told, chat) -> None:
    alice = ours.actor("member")
    sent = send(alice, chat)
    ((task_id, title, body, agent, by),) = tasks(db_conn, ours.tenant)
    assert (title, body, agent, by) == ("Chase order 1042.", JOB, "shipping", alice.user_id)

    everything = json.dumps([title, body, told])
    assert WORDS not in everything and chat["id"] not in everything
    (start,) = [e for e in told if e["type"] == "task.assigned"]
    assert start["payload"]["task_id"] == task_id and start["tenant_id"] == ours.tenant
    assert start["payload"]["handed_over"] is True

    dal.create_task("Ordinary", "x", assigned_to_agent="shipping", tenant_id=ours.tenant)
    assert "handed_over" not in told[-1]["payload"], "the engine asks about jobs alone"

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


@pytest.mark.parametrize("broke", ["create_task", "publish_task_assigned"])
def test_an_error_on_the_way_leaves_nothing_and_can_be_sent_again(
    ours, db_conn, chat, monkeypatch, broke
) -> None:
    alice, name = ours.actor("member"), str(uuid.uuid4())
    with monkeypatch.context() as patched:
        patched.setattr(dal, broke, MagicMock(side_effect=RuntimeError("no")))
        with pytest.raises(RuntimeError):
            send(alice, chat, handoff_id=name)
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM assistant_handoffs")
        assert cur.fetchone()[0] == 0
    assert tasks(db_conn, ours.tenant) == [] and len(said(ours, chat)) == 1
    assert send(alice, chat, handoff_id=name)["status"] == "sent"


@pytest.mark.parametrize("before", ["create_task", "publish_task_assigned"])
def test_a_retry_after_the_sender_was_killed_sends_the_job(
    ours, db_conn, told, chat, papers, monkeypatch, before
) -> None:
    """Nothing tidies up after a kill, so the row that says it was sent is there."""
    alice, name = ours.actor("member"), str(uuid.uuid4())
    with monkeypatch.context() as patched:
        patched.setattr(dal, before, MagicMock(side_effect=SystemExit))
        patched.setattr(handoff, "_forget", lambda _row: None)
        with pytest.raises(SystemExit):
            send(alice, chat, handoff_id=name, file_ids=[papers["a.txt"]])
    sent = send(alice, chat, handoff_id=name, file_ids=[papers["a.txt"]])
    assert [t[0] for t in tasks(db_conn, ours.tenant)] == [sent["taskId"]]
    (start,) = [e for e in told if e["type"] == "task.assigned"]
    assert start["payload"]["task_id"] == sent["taskId"]
    assert copies(ours, sent) == [("a.txt", b"a.txt")]
    assert send(alice, chat, handoff_id=name) == sent


def test_one_hand_off_is_sent_by_one_request_at_a_time(ours, chat, monkeypatch) -> None:
    """Or a second click would take the first one's job for one that was broken off."""
    held = []

    def start(row: dict[str, Any], _text: str) -> bool:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted")
            held.append(cur.fetchone()[0])
        return True

    monkeypatch.setattr(handoff, "_start", start)
    send(ours.actor("member"), chat)
    assert held == [1]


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
    handoff.could_not_finish(ours.tenant, sent["taskId"], "shipping")
    assert "could not start on" in said(ours, chat)[-1]["content"], "no run of it yet"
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
    assert WORDS not in job and chat["id"] not in job
    assert handoff.job_for(ours.tenant, sent["taskId"], "another") is None
    assert handoff.job_for(firms.theirs.tenant, sent["taskId"], "shipping") is None
    assert handoff.job_for(ours.tenant, ours.tasks["TODO"], "helper") is None
    assert handoff.job_for(ours.tenant, "not an id", "shipping") is None


def test_another_company_sees_no_hand_off(ours, firms, db_conn, chat) -> None:
    send(ours.actor("member"), chat)
    with tenant_scope(firms.theirs.tenant), get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM assistant_handoffs")
        assert cur.fetchone()[0] == 0


# ─── files ───────────────────────────────────────────────────────────────


@pytest.fixture
def papers(ours, chat) -> dict[str, str]:
    """Two files of the chat, by name."""
    alice = ours.actor("member")
    made = {n: files.add_file(alice, name=n, data=n.encode())["id"] for n in ("a.txt", "b.txt")}
    files.attach(alice, chat["id"], list(made.values()))
    return made


def copies(ours, sent) -> list[tuple[str, bytes]]:
    found, after = [], -1
    while file := handoff.next_file(ours.tenant, sent["taskId"], after):
        found.append((file.name, file.data))
        after = file.position
    return found


def nothing_was_sent(ours, db_conn, told, chat) -> bool:
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM assistant_handoffs")
        rows = cur.fetchone()[0]
    return (rows, tasks(db_conn, ours.tenant), told, len(said(ours, chat))) == (0, [], [], 1)


def test_the_agent_gets_the_files_that_were_ticked_and_no_other(ours, db_conn, chat, papers):
    sent = send(ours.actor("member"), chat, file_ids=[papers["b.txt"]])
    assert sent["files"] == [{"id": papers["b.txt"], "name": "b.txt"}]
    assert said(ours, chat)[-1]["items"] == [sent]
    assert copies(ours, sent) == [("b.txt", b"b.txt")]
    assert copies(ours, send(ours.actor("member"), chat)) == []


def test_a_file_of_the_chats_project_can_go_too(ours, db_conn, told) -> None:
    alice = ours.actor("member")
    project = store.create_project(alice, name="Move")["id"]
    plan = files.add_file(alice, name="plan.txt", data=b"plan", project_id=project)["id"]
    inside = store.create_chat(alice, project_id=project)
    assert copies(ours, send(alice, inside, file_ids=[plan])) == [("plan.txt", b"plan")]
    with pytest.raises(AssistantNotFound):
        send(alice, store.create_chat(alice), file_ids=[plan])


@pytest.mark.parametrize("whose", ["another person's", "another chat's", "unsent", "no id"])
def test_any_other_file_sends_nothing(ours, db_conn, told, chat, papers, whose) -> None:
    alice, bob = ours.actor("member"), ours.actor("user")
    other = str(uuid.uuid4()) if whose != "no id" else "own-file"
    if whose == "another person's":
        other = files.add_file(bob, name="c.txt", data=b"c")["id"]
        files.attach(bob, store.create_chat(bob)["id"], [other])
    elif whose == "another chat's":
        other = files.add_file(alice, name="c.txt", data=b"c")["id"]
        files.attach(alice, store.create_chat(alice)["id"], [other])
    elif whose == "unsent":
        other = files.add_file(alice, name="c.txt", data=b"c")["id"]
    with pytest.raises(AssistantNotFound):
        send(alice, chat, file_ids=[papers["a.txt"], other])
    assert nothing_was_sent(ours, db_conn, told, chat)


def test_a_file_deleted_before_sending_sends_nothing(ours, db_conn, told, chat, papers) -> None:
    alice = ours.actor("member")
    files.delete_file(alice, papers["a.txt"])
    with pytest.raises(AssistantNotFound):
        send(alice, chat, file_ids=list(papers.values()))
    assert nothing_was_sent(ours, db_conn, told, chat)


def test_files_are_a_short_list(ours, db_conn, told, chat, papers) -> None:
    for wrong in ("a.txt", [str(uuid.uuid4()) for _ in range(files.MAX_MESSAGE_FILES + 1)]):
        with pytest.raises(AssistantInvalid):
            send(ours.actor("member"), chat, file_ids=wrong)
    assert nothing_was_sent(ours, db_conn, told, chat)


def test_a_retry_says_what_went_even_when_the_file_is_gone(ours, db_conn, chat, papers) -> None:
    alice, name = ours.actor("member"), str(uuid.uuid4())
    first = send(alice, chat, handoff_id=name, file_ids=[papers["a.txt"]])
    files.delete_file(alice, papers["a.txt"])
    again = send(alice, chat, handoff_id=name, file_ids=list(papers.values()))
    assert again == first and len(tasks(db_conn, ours.tenant)) == 1
    assert copies(ours, first) == [("a.txt", b"a.txt")], "the agent has its own copy"


@pytest.mark.parametrize("end", ["finished", "deleted"])
def test_the_copy_goes_when_the_job_ends(
    ours, db_conn, chat, papers, end, tmp_path, monkeypatch
) -> None:
    from robothor.engine import attachments

    monkeypatch.setattr(attachments, "_workspace_root", lambda _w=None: tmp_path)
    sent = send(ours.actor("member"), chat, file_ids=[papers["a.txt"]])
    other = send(ours.actor("member"), chat, file_ids=[papers["a.txt"]])
    for job in (sent, other):
        attachments.save_attachment(
            chat_id=job["taskId"], file_id="", file_unique_id="1", name="a.txt", data=b"a",
            kind="document", channel=handoff.TAG,
        )  # fmt: skip
    if end == "finished":
        finish(ours, sent["taskId"], "Done.")
    else:
        dal.delete_task(sent["taskId"], tenant_id=ours.tenant)
    assert copies(ours, sent) == [] and copies(ours, other) != []
    assert [p.parts[-3] for p in tmp_path.rglob("*a.txt")] == [other["taskId"]]
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM assistant_handoff_files WHERE data IS NOT NULL")
        assert cur.fetchone()[0] == 1
    assert files.get_file(ours.actor("member"), papers["a.txt"]), "the person's own stays"


def test_copies_left_on_another_machine_go_with_the_daily_clean_up(
    ours, db_conn, chat, papers, tmp_path, monkeypatch
) -> None:
    from robothor.engine import attachments

    sent = send(ours.actor("member"), chat, file_ids=[papers["a.txt"]])
    monkeypatch.setattr(attachments, "_workspace_root", lambda _w=None: tmp_path / "elsewhere")
    finish(ours, sent["taskId"], "Done.")
    monkeypatch.setattr(attachments, "_workspace_root", lambda _w=None: tmp_path)
    working = send(ours.actor("member"), chat, file_ids=[papers["a.txt"]])
    root = tmp_path / "inbox" / handoff.TAG
    for name in (sent["taskId"], working["taskId"], "not-a-job"):
        (root / name).mkdir(parents=True)
    assert handoff.drop_old_copies() == 1
    assert {p.name for p in root.iterdir()} == {working["taskId"], "not-a-job"}


def test_another_company_gets_no_copy(ours, firms, db_conn, chat, papers) -> None:
    sent = send(ours.actor("member"), chat, file_ids=[papers["a.txt"]])
    assert handoff.next_file(firms.theirs.tenant, sent["taskId"]) is None
