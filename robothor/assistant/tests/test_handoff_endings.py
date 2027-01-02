"""How a job from a private chat ends, as its chat is told, on a real Postgres."""

from __future__ import annotations

import threading
import time
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from robothor.assistant import files, handoff
from robothor.assistant.tests.test_handoff import (  # noqa: F401 - pytest fixtures
    chat,
    copies,
    finish,
    papers,
    said,
    send,
    told,
)
from robothor.crm import dal
from robothor.engine.models import AgentRun, RunStatus, TriggerType
from robothor.engine.run_finalizer import RunFinalizationMixin

pytestmark = pytest.mark.integration


class _Finalizer(RunFinalizationMixin):
    config = SimpleNamespace(workspace=None)  # type: ignore[assignment]


@pytest.fixture
def job(ours, db_conn, chat):  # noqa: F811
    return send(ours.actor("member"), chat)


@pytest.fixture
def last(ours, chat):  # noqa: F811
    """What the chat was told last, and how many lines it has."""
    return lambda: said(ours, chat)[-1]["content"]


@pytest.fixture
def run(ours, db_conn, job):
    """A run of the job, as it is stored while it goes and by the engine when it ends."""
    made = 0

    def add(status: str = "running", words: str | None = None, **over: Any) -> AgentRun:
        nonlocal made
        made += 1
        fields = {"id": str(uuid.uuid4()), "parent": None, **over}
        with db_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO agent_runs (id, tenant_id, agent_id, trigger_type, status, task_id, "
                "output_text, parent_run_id, created_at) VALUES "
                "(%s, %s, 'shipping', 'hook', %s, %s, %s, %s, now() + %s * interval '1 second')",
                (fields["id"], ours.tenant, status, job["taskId"], words, fields["parent"], made),
            )
        return AgentRun(
            id=fields["id"],
            tenant_id=ours.tenant,
            agent_id="shipping",
            trigger_type=TriggerType.HOOK,
            task_id=job["taskId"],
            parent_run_id=fields["parent"],
        )

    return add


def end(run: AgentRun, words: str | None, status: RunStatus = RunStatus.COMPLETED) -> None:
    run.status, run.output_text = status, words
    _Finalizer()._persist_run_sync(run)


def hold_open(ours, job) -> None:
    """The agent plans to come back to it, so its run does not close the task."""
    dal.update_task(
        job["taskId"],
        status="IN_PROGRESS",
        requires_human=True,
        question_for_operator="Which order?",
        tenant_id=ours.tenant,
    )


def status_of(ours, job) -> str:
    return str(dal.get_task(job["taskId"], tenant_id=ours.tenant)["status"])


def test_the_chat_gets_the_answer_when_the_agent_closed_the_job_itself(ours, job, run, last):
    """Its run is still going then, and the note it closes the task with is not the answer."""
    going = run()
    finish(ours, job["taskId"], "Closed: see my answer.")
    assert "Sent to" in last()
    end(going, "It ships on Friday.")
    assert "It ships on Friday." in last() and "Closed:" not in last()
    end(going, "It ships on Friday.")
    assert last().count("It ships") == 1


def test_a_run_that_closes_its_job_is_reported_once(ours, chat, job, run, last):  # noqa: F811
    going = run()
    end(going, "It ships on Friday.")
    assert status_of(ours, job) == "DONE"
    assert "has finished" in last() and "It ships on Friday." in last()
    assert len(said(ours, chat)) == 3


def test_only_the_last_finished_run_of_the_job_answers(ours, job, run, last) -> None:
    run("completed", "The oldest")
    answer = run("completed", "It ships on Friday.")
    run("completed", "A helper's", parent=answer.id)
    run("failed", "Half of it")
    finish(ours, job["taskId"], "Done.")
    assert "It ships on Friday." in last()
    for other in ("The oldest", "A helper's", "Half of it"):
        assert other not in last()


def test_a_helpers_run_ends_nothing(ours, chat, job, run) -> None:  # noqa: F811
    going = run()
    hold_open(ours, job)
    end(run(parent=going.id), "A helper's")
    assert len(said(ours, chat)) == 2


def test_an_agent_that_stops_with_the_job_open_is_heard(ours, chat, job, run, last):  # noqa: F811
    hold_open(ours, job)
    first = run()
    end(first, "Which order do you mean?")
    assert status_of(ours, job) != "DONE"
    assert "still open" in last() and "Which order do you mean?" in last()
    assert "finished" not in last() and job["taskId"] in last()
    end(first, "Which order do you mean?")
    assert len(said(ours, chat)) == 3, "once for each run"

    # The job goes on, and its real answer still comes.
    assert dal.answer_question(job["taskId"], "1042", "a-person", tenant_id=ours.tenant)
    end(run(), "It ships on Friday.")
    assert "has finished" in last() and "It ships on Friday." in last()


def test_a_question_that_was_answered_and_closed_ends_the_job(ours, chat, job, run, last):  # noqa: F811
    hold_open(ours, job)
    end(run(), "Which order do you mean?")
    closed = dal.answer_question(
        job["taskId"], "Never mind", "a-person", advance_to="DONE", tenant_id=ours.tenant
    )
    assert closed is True and status_of(ours, job) == "DONE"
    assert "closed" in last() and "Which order" not in last(), "that was said before"
    assert len(said(ours, chat)) == 4


def test_a_run_that_was_stopped_is_said(ours, job, run, last) -> None:
    end(run(), None, RunStatus.CANCELLED)
    assert "stopped" in last() and "still open" in last()


def test_a_run_that_failed_is_said_when_it_is_given_up_and_not_before(ours, chat, job, run):  # noqa: F811
    end(run(), None, RunStatus.FAILED)
    assert len(said(ours, chat)) == 2
    handoff.could_not_finish(ours.tenant, job["taskId"], "another")
    assert len(said(ours, chat)) == 2
    handoff.could_not_finish(ours.tenant, job["taskId"], "shipping")
    assert "could not finish" in said(ours, chat)[-1]["content"]


def test_nothing_is_given_up_after_the_answer(ours, chat, job) -> None:  # noqa: F811
    finish(ours, job["taskId"], "It ships on Friday.")
    handoff.could_not_finish(ours.tenant, job["taskId"], "shipping")
    assert len(said(ours, chat)) == 3


def test_a_run_of_any_other_task_says_nothing(ours, db_conn, chat) -> None:  # noqa: F811
    other = AgentRun(
        tenant_id=ours.tenant, agent_id="shipping", task_id=ours.tasks["TODO"], id=str(uuid.uuid4())
    )
    end(other, "Done.")
    assert len(said(ours, chat)) == 1


def test_an_end_that_nobody_reported_is_found_by_the_daily_clean_up(ours, job, run, last, db_conn):
    """The engine stopped between the end of the task and the end of the run."""
    going = run()
    finish(ours, job["taskId"], "Closed.")
    assert handoff.answer_missed() == 0, "it is still being worked on"
    with db_conn.cursor() as cur:
        cur.execute("UPDATE agent_runs SET status = 'timeout' WHERE id = %s", (going.id,))
    assert handoff.answer_missed() == 1
    assert "Closed." in last()
    assert handoff.answer_missed() == 0


def test_the_copies_of_a_job_nobody_closes_go_in_the_end(
    ours,
    db_conn,
    chat,  # noqa: F811
    papers,  # noqa: F811
    tmp_path,
    monkeypatch,
) -> None:
    from robothor.engine import attachments, retention

    monkeypatch.setattr(attachments, "_workspace_root", lambda _w=None: tmp_path)
    old, new = (send(ours.actor("member"), chat, file_ids=[papers["a.txt"]]) for _ in range(2))
    for job in (old, new):  # noqa: F811
        (tmp_path / "inbox" / handoff.TAG / job["taskId"]).mkdir(parents=True)
    policy = retention.RETENTION_POLICY["assistant_handoff_files"]
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE assistant_handoff_files SET created_at = now() - make_interval(days => %s) "
            "WHERE handoff_id = %s",
            (policy["days"] + 1, old["id"]),
        )
    assert retention._cleanup_table("assistant_handoff_files", **policy) == 1
    assert handoff.drop_old_copies() == 1
    assert copies(ours, old) == [] and copies(ours, new) != []
    assert [p.name for p in (tmp_path / "inbox" / handoff.TAG).iterdir()] == [new["taskId"]]
    assert files.get_file(ours.actor("member"), papers["a.txt"])


def test_two_that_finish_at_once_give_one_answer(firms, db_dsn, monkeypatch) -> None:
    """On two connections of their own, so this is committed and removed again."""
    from contextlib import contextmanager

    import psycopg2

    from robothor.assistant import store

    @contextmanager
    def connect(**_: Any):
        conn = psycopg2.connect(db_dsn)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    monkeypatch.setattr(store, "get_connection", connect)
    told: list[str] = []  # noqa: F811

    def say(_tenant: str, _chat: str, text: str, **_: Any) -> bool:
        told.append(text)
        time.sleep(0.5)
        return True

    monkeypatch.setattr(handoff, "_say", say)
    monkeypatch.setattr(handoff, "_drop_copies", lambda _task: None)
    tenant, task = f"two-finishers-{uuid.uuid4().hex[:8]}", str(uuid.uuid4())
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'x')", (tenant,))
            cur.execute(
                "INSERT INTO crm_tasks (id, tenant_id, title, status, resolution) "
                "VALUES (%s, %s, 'x', 'DONE', 'ok')",
                (task, tenant),
            )
            cur.execute(
                "INSERT INTO assistant_handoffs (tenant_id, user_id, chat_id, task_id, agent_id, "
                "agent_name) VALUES (%s, %s, %s, %s, 'shipping', 'Shipping')",
                (tenant, str(uuid.uuid4()), str(uuid.uuid4()), task),
            )
        both = [
            threading.Thread(target=handoff.task_changed, args=(tenant, task)) for _ in range(2)
        ]
        for one in both:
            one.start()
        for one in both:
            one.join(20)
        assert len(told) == 1
    finally:
        with connect() as conn, conn.cursor() as cur:
            for table, column in (
                ("assistant_handoffs", "tenant_id"),
                ("crm_tasks", "tenant_id"),
                ("crm_tenants", "id"),
            ):
                cur.execute(f"DELETE FROM {table} WHERE {column} = %s", (tenant,))
