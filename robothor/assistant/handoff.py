"""Giving a job from a private chat to an agent.

The job is a CRM task like any other: the company sees it in Work, the agent
works on it under its own account, and its answer comes back to the chat. The
task holds the words the person looked over and sent. Which chat they came from
is in ``assistant_handoffs`` alone, so nothing the agent is given, its run
included, leads back to the chat or to the person's own connections.

Files the person ticked go as copies made when the job is sent. The engine puts
them in the workspace inbox for the agent (``robothor/engine/handed_over.py``),
where it finds every file it is sent, and both copies go when the job ends.

The engine starts the agent from the same ``crm:task.assigned`` event as every
assignment (``robothor/engine/hooks.py``), whether or not its manifest asks for
that event. The event of a job says ``handed_over``; every other task is started
as it always was, without a question to this module.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from robothor.assistant.errors import (
    AssistantInvalid,
    AssistantNotFound,
    AssistantUnavailable,
)
from robothor.assistant.files import MAX_MESSAGE_FILES
from robothor.assistant.keys import assistant_session_key
from robothor.assistant.store import MAX_TEXT, _cursor, _person, _text, get_chat
from robothor.db.connection import tenant_scope
from robothor.rooms.keys import canonical_uuid

if TYPE_CHECKING:
    from collections.abc import Iterator

    from robothor.rooms.access import Actor

logger = logging.getLogger(__name__)

#: ``kind`` of the chat message that says how a job ended. Its words are the
#: agent's, so the Assistant reads them as data (``engine/assistant_chat.py``).
ANSWER = "handoff_answer"
TAG = "handoff"
_TITLE_CHARS = 80

_BRIEF = (
    "A person on your team gave you this job. Do it, and end with the answer they "
    "should read: it is sent to them as you write it."
)


def _say(tenant: str, chat_id: str, text: str, **extras: Any) -> bool:
    """One line in the chat from the Assistant. False when the chat is gone."""
    from robothor.engine.chat_store import save_message

    key = assistant_session_key(chat_id)
    saved = save_message(key, "assistant", text, "webchat", tenant, extras)
    return saved is not None


def _job_link(task_id: str) -> str:
    return f"[Open the job](/?v=work&tab=tasks&task={task_id})"


def _sent(row: dict[str, Any], text: str, files: list[dict[str, str]]) -> dict[str, Any]:
    """The hand-off as the chat's sheet shows it."""
    return {
        "kind": "handoff",
        "id": row["id"],
        "title": f"For {row['agent_name']}",
        "agentId": row["agent_id"],
        "text": text,
        "files": files,
        "status": "sent",
        "taskId": row["task_id"],
    }


_ROW = (
    "h.id::text AS id, h.chat_id::text AS chat_id, h.task_id::text AS task_id, "
    "h.agent_id, h.agent_name"
)


def _earlier(cur: Any, row: dict[str, Any]) -> dict[str, Any] | None:
    """What was sent from this chat under this id."""
    cur.execute(
        f"SELECT {_ROW}, (SELECT t.body FROM crm_tasks t WHERE t.tenant_id = h.tenant_id "
        "AND t.id = h.task_id) AS body FROM assistant_handoffs h "
        "WHERE h.tenant_id = %(tenant_id)s AND h.id = %(id)s "
        "AND h.user_id = %(user_id)s AND h.chat_id = %(chat_id)s",
        row,
    )
    found = cur.fetchone()
    if found is None:
        return None
    cur.execute(
        "SELECT file_id::text AS id, name FROM assistant_handoff_files "
        "WHERE tenant_id = %(tenant_id)s AND handoff_id = %(id)s ORDER BY position",
        row,
    )
    return _sent(found, found["body"] or "", [dict(f) for f in cur.fetchall()])


def _wanted(file_ids: Any) -> list[str]:
    if not isinstance(file_ids, list) or len(file_ids) > MAX_MESSAGE_FILES:
        raise AssistantInvalid(f"A job can carry {MAX_MESSAGE_FILES} files at most.")
    ids = [canonical_uuid(i) for i in file_ids]
    if None in ids:
        raise AssistantNotFound
    return list(dict.fromkeys(i for i in ids if i))


def _claim(row: dict[str, Any], text: str, wanted: list[str]) -> tuple[bool, dict[str, Any]]:
    """Write the hand-off and its copies down, and whether that is new: under an
    id already sent it is the one that was."""
    with _cursor() as cur:
        earlier = _earlier(cur, row)
        if earlier:
            return False, earlier
        cur.execute(
            # Held until the copies are made. One that is gone stops the whole job.
            "SELECT f.id::text AS id, f.name FROM assistant_files f JOIN assistant_chats c "
            "ON c.tenant_id = f.tenant_id AND c.user_id = f.user_id "
            "AND (c.id = f.chat_id OR c.project_id = f.project_id) "
            "WHERE f.tenant_id = %(tenant_id)s AND f.user_id = %(user_id)s::uuid "
            "AND c.id = %(chat_id)s::uuid AND f.id = ANY(%(wanted)s::uuid[]) FOR SHARE OF f",
            {**row, "wanted": wanted},
        )
        found = {f["id"]: dict(f) for f in cur.fetchall()}
        if len(found) < len(wanted):
            raise AssistantNotFound
        cur.execute(
            "INSERT INTO assistant_handoffs "
            "(tenant_id, id, user_id, chat_id, task_id, agent_id, agent_name) "
            "VALUES (%(tenant_id)s, %(id)s, %(user_id)s, %(chat_id)s, %(task_id)s, "
            "%(agent_id)s, %(agent_name)s) ON CONFLICT (tenant_id, id) DO NOTHING RETURNING 1",
            row,
        )
        if cur.fetchone() is None:  # sent a moment ago, or not from this chat
            earlier = _earlier(cur, row)
            if earlier is None:
                raise AssistantInvalid("This job cannot be sent from here.")
            return False, earlier
        for position, file_id in enumerate(wanted):
            cur.execute(
                "INSERT INTO assistant_handoff_files "
                "(tenant_id, handoff_id, position, file_id, name, type, data) "
                "SELECT tenant_id, %(id)s, %(position)s, id, name, type, data "
                "FROM assistant_files WHERE tenant_id = %(tenant_id)s AND id = %(file_id)s::uuid",
                {**row, "position": position, "file_id": file_id},
            )
    return True, _sent(row, text, [found[i] for i in wanted])


@contextmanager
def _one_at_a_time(row: dict[str, Any]) -> Iterator[None]:
    """Holds this hand-off, so that one still without ``sent_at`` was broken off."""
    with _cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"handoff:{row['tenant_id']}:{row['id']}",),
        )
        yield


def _clear_broken_off(row: dict[str, Any]) -> None:
    """Remove what is left of this hand-off if its sender stopped halfway: the
    agent was never sent for, and the job would wait for it forever."""
    with _cursor() as cur:
        cur.execute(
            "SELECT task_id::text AS task_id FROM assistant_handoffs "
            "WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND user_id = %(user_id)s "
            "AND chat_id = %(chat_id)s AND sent_at IS NULL",
            row,
        )
        left = cur.fetchone()
    if left:
        _forget({**row, "task_id": left["task_id"]})


def _mark_sent(row: dict[str, Any]) -> None:
    with _cursor() as cur:
        cur.execute(
            "UPDATE assistant_handoffs SET sent_at = now() "
            "WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            row,
        )


def _forget(row: dict[str, Any]) -> None:
    from robothor.crm.dal import delete_task

    with _cursor() as cur:
        cur.execute(
            "DELETE FROM assistant_handoffs WHERE tenant_id = %(tenant_id)s AND id = %(id)s", row
        )
    delete_task(row["task_id"], tenant_id=row["tenant_id"])


def _start(row: dict[str, Any], text: str) -> bool:
    """Make the task and start its agent. False when either did not happen."""
    from robothor.crm import dal

    title = next(line for line in text.splitlines() if line.strip()).strip()[:_TITLE_CHARS]
    made = dal.create_task(
        title,
        text,
        task_id=row["task_id"],
        created_by_agent=row["user_id"],
        assigned_to_agent=row["agent_id"],
        tags=[TAG],
        tenant_id=row["tenant_id"],
        publish_assigned=False,  # below, where a failure is seen
    )
    return made == row["task_id"] and dal.publish_task_assigned(
        row["tenant_id"],
        actor=row["user_id"],
        task_id=row["task_id"],
        assigned_to_agent=row["agent_id"],
        tags=[TAG],
        person_id=None,
        company_id=None,
        created_by_agent=row["user_id"],
        handed_over=True,
    )


def hand_off(
    actor: Actor,
    chat_id: Any,
    *,
    agent_id: str,
    agent_name: str,
    text: Any,
    file_ids: Any = None,
    handoff_id: Any = None,
) -> dict[str, Any]:
    """Give ``text`` and copies of these files, and nothing else, to an agent. The
    caller has checked that the person may use that agent. A file must be this
    chat's or its project's; if one is not there, nothing is sent. One
    ``handoff_id`` is sent once, however often asked."""
    from robothor.secrets.redaction import redact

    tenant, user = _person(actor)
    chat = get_chat(actor, chat_id)["id"]
    text = redact(_text(text, "The job", MAX_TEXT, required=True))
    name = str(uuid.uuid4()) if handoff_id is None else canonical_uuid(handoff_id)
    if name is None:
        raise AssistantInvalid("This job cannot be sent from here.")
    row = {
        "tenant_id": tenant,
        "id": name,
        "user_id": user,
        "chat_id": chat,
        "task_id": str(uuid.uuid4()),
        "agent_id": agent_id,
        "agent_name": agent_name,
    }
    wanted = _wanted([] if file_ids is None else file_ids)
    with _one_at_a_time(row):
        _clear_broken_off(row)
        new, sent = _claim(row, text, wanted)
        if not new:
            return sent
        try:
            started = _start(row, text)
            if started:
                _mark_sent(row)
        except BaseException:
            _forget(row)
            raise
        if not started:
            _forget(row)
            raise AssistantUnavailable("The job could not be sent. Try again in a moment.")
    try:
        _say(tenant, chat, f"Sent to {agent_name}. {_job_link(row['task_id'])}", items=[sent])
    except Exception as exc:  # noqa: BLE001 - the agent is at work; the job is in Work
        logger.error("A sent hand-off could not be noted in its chat: %s", type(exc).__name__)
    return sent


def job_for(tenant_id: str, task_id: str, agent_id: str) -> str | None:
    """What to tell ``agent_id`` about a task a person handed it; None for any other task."""
    task = canonical_uuid(task_id)
    if task is None:
        return None
    with tenant_scope(tenant_id), _cursor(read_only=True) as cur:
        cur.execute(
            "SELECT t.body FROM assistant_handoffs h "
            "JOIN crm_tasks t ON t.tenant_id = h.tenant_id AND t.id = h.task_id "
            "WHERE h.tenant_id = %s AND h.task_id = %s::uuid AND h.agent_id = %s "
            "AND t.deleted_at IS NULL",
            (tenant_id, task, agent_id),
        )
        row = cur.fetchone()
    return f"{_BRIEF}\n\n{row['body']}" if row else None


@dataclass(frozen=True)
class HandedFile:
    id: str
    name: str
    type: str
    data: bytes
    position: int = 0


def next_file(tenant_id: str, task_id: str, after: int = -1) -> HandedFile | None:
    """The copy that went with a job behind ``after``; None behind the last, and
    once the job has ended. One a call, so that they are never in memory together."""
    with tenant_scope(tenant_id), _cursor(read_only=True) as cur:
        cur.execute(
            "SELECT f.file_id::text AS id, f.name, f.type, f.data, f.position "
            "FROM assistant_handoff_files f JOIN assistant_handoffs h "
            "ON h.tenant_id = f.tenant_id AND h.id = f.handoff_id "
            "WHERE f.tenant_id = %s AND h.task_id = %s::uuid AND f.data IS NOT NULL "
            "AND f.position > %s ORDER BY f.position LIMIT 1",
            (tenant_id, task_id, after),
        )
        row = cur.fetchone()
    return HandedFile(**{**row, "data": bytes(row["data"])}) if row else None


def _drop_copies(task_id: str) -> None:
    """The agent's copies in this machine's workspace, if any are here."""
    from robothor.engine.attachments import inbox_root

    shutil.rmtree(inbox_root(channel=TAG) / task_id, ignore_errors=True)


def drop_old_copies() -> int:
    """Remove the copies of jobs that ended on another machine, or that nobody
    closed in time (``engine/retention.py``). Returns how many jobs."""
    from robothor.engine.attachments import inbox_root

    root = inbox_root(channel=TAG)
    here = [p.name for p in root.iterdir() if canonical_uuid(p.name)] if root.is_dir() else []
    if not here:
        return 0
    with _cursor(read_only=True) as cur:
        cur.execute(
            "SELECT task_id::text AS id FROM assistant_handoffs "
            "h WHERE task_id = ANY(%s::uuid[]) AND (answered_at IS NOT NULL OR NOT EXISTS ("
            "SELECT 1 FROM assistant_handoff_files f WHERE f.tenant_id = h.tenant_id "
            "AND f.handoff_id = h.id AND f.data IS NOT NULL))",
            (here,),
        )
        ended = [r["id"] for r in cur.fetchall()]
    for task_id in ended:
        _drop_copies(task_id)
    return len(ended)


def _runs(which: str, *more: str) -> str:
    """The last run of a job, not one a run of it started, that is ``which``."""
    columns = ", ".join(["r.id::text AS id", "r.status", "r.output_text AS words", *more])
    return (
        f"LEFT JOIN LATERAL (SELECT {columns} FROM agent_runs r "
        "WHERE r.tenant_id = h.tenant_id AND r.task_id = h.task_id "
        f"AND r.parent_run_id IS NULL AND {which} ORDER BY r.created_at DESC LIMIT 1)"
    )


_STATE = (
    f"SELECT {_ROW}, h.told_run_id::text AS told, t.status = 'DONE' AS done, "
    "t.deleted_at IS NOT NULL AS deleted, t.resolution, going.id IS NOT NULL AS going, "
    "answer.id AS answer_id, answer.words AS answer, "
    "last.id AS last_id, last.status AS last_status, last.words AS last_words "
    "FROM assistant_handoffs h "
    "JOIN crm_tasks t ON t.tenant_id = h.tenant_id AND t.id = h.task_id "
    + _runs("r.status IN ('pending', 'running')")
    + " going ON true "
    + _runs("r.status = 'completed'")
    + " answer ON true "
    + _runs("true")
    + " last ON true "
    "WHERE h.tenant_id = %s AND h.task_id = %s::uuid AND h.answered_at IS NULL FOR UPDATE OF h"
)


def _the_end(row: dict[str, Any], link: str) -> str | None:
    """What to say of a job that has ended; None while it has not."""
    if row["deleted"]:
        return f"The job for {row['agent_name']} was deleted in Work."
    if row["going"] or not row["done"]:  # what it says at its end is the answer
        return None
    # The run's own words: a resolution keeps only the start of them.
    if row["answer_id"] and row["answer_id"] != row["told"]:
        return f"{row['agent_name']} has finished. {link}\n\n{row['answer'] or ''}"
    said = "was closed in Work" if row["told"] else "has ended"
    return f"The job for {row['agent_name']} {said}. {link}\n\n{row['resolution'] or ''}"


#: How a run ended that is not tried again, though its job may still be open.
_ENDED_OPEN = {"completed": "stopped", "cancelled": "was stopped before it finished"}


def _still_open(row: dict[str, Any], link: str) -> str | None:
    """What to say of a run that ended and left its job open. A failed one is
    tried again, and given up in :func:`could_not_finish`."""
    if row["going"] or row["last_id"] == row["told"]:
        return None
    if row["last_status"] not in _ENDED_OPEN:
        return None
    return (
        f"{row['agent_name']} {_ENDED_OPEN[row['last_status']]}. The job is still open. {link}"
        f"\n\n{row['last_words'] or ''}"
    )


def task_changed(tenant_id: str, task_id: str, *, run_ended: bool = False) -> None:
    """Tell the chat how the job ended, once it has. Called for every task that
    changed, and for every task's run once it is stored (``run_ended``), when a
    job that stays open is said too."""
    task = canonical_uuid(task_id)
    if task is None:
        return
    with tenant_scope(tenant_id), _cursor() as cur:
        cur.execute(_STATE, (tenant_id, task))
        row = cur.fetchone()
        if row is None:
            return
        link = _job_link(task)
        if text := _the_end(row, link):
            _say(tenant_id, row["chat_id"], text.strip(), kind=ANSWER)
            cur.execute(
                "UPDATE assistant_handoffs SET answered_at = now() "
                "WHERE tenant_id = %s AND task_id = %s::uuid",
                (tenant_id, task),
            )
            cur.execute(
                "UPDATE assistant_handoff_files SET data = NULL "
                "WHERE tenant_id = %s AND handoff_id = %s::uuid",
                (tenant_id, row["id"]),
            )
        elif run_ended and (text := _still_open(row, link)):
            _say(tenant_id, row["chat_id"], text.strip(), kind=ANSWER)
            _heard(cur, tenant_id, task, row["last_id"])
            return
        else:
            return
    _drop_copies(task)


#: Longer than an engine goes on trying to start a job (``engine/hooks.py``).
_GIVEN_UP_AFTER = "interval '2 hours'"
#: ``told_run_id`` of a job its chat was told of before any run of it.
_NO_RUN = str(uuid.UUID(int=0))


def answer_missed() -> int:
    """Say what a chat was never told, because the engine stopped or the database was
    away just then: how a job ended, and that one which is still open is no longer
    tried. Returns how many."""
    with _cursor() as cur:
        cur.execute(
            "SELECT h.tenant_id, h.task_id::text AS task_id FROM assistant_handoffs h "
            "JOIN crm_tasks t ON t.tenant_id = h.tenant_id AND t.id = h.task_id "
            "WHERE h.answered_at IS NULL AND (t.deleted_at IS NOT NULL OR t.status = 'DONE' "
            "AND NOT EXISTS (SELECT 1 FROM agent_runs r WHERE r.tenant_id = h.tenant_id "
            "AND r.task_id = h.task_id AND r.parent_run_id IS NULL "
            "AND r.status IN ('pending', 'running')))"
        )
        missed = [(r["tenant_id"], r["task_id"]) for r in cur.fetchall()]
        cur.execute(
            "SELECT h.tenant_id, h.task_id::text AS task_id, h.agent_id, last.status "
            "FROM assistant_handoffs h "
            "JOIN crm_tasks t ON t.tenant_id = h.tenant_id AND t.id = h.task_id "
            + _runs("true", "r.completed_at")
            + " last ON true "
            "WHERE h.answered_at IS NULL AND t.deleted_at IS NULL AND t.status <> 'DONE' "
            "AND last.status IS DISTINCT FROM 'pending' "
            "AND last.status IS DISTINCT FROM 'running' "
            "AND h.told_run_id IS DISTINCT FROM coalesce(last.id, %s)::uuid "
            f"AND coalesce(last.completed_at, h.sent_at) < now() - {_GIVEN_UP_AFTER}",
            (_NO_RUN,),
        )
        unheard = cur.fetchall()
    for tenant_id, task_id in missed:
        task_changed(tenant_id, task_id)
    for job in unheard:
        if job["status"] in _ENDED_OPEN:
            task_changed(job["tenant_id"], job["task_id"], run_ended=True)
        else:
            could_not_finish(job["tenant_id"], job["task_id"], job["agent_id"])
    return len(missed) + len(unheard)


def could_not_finish(tenant_id: str, task_id: str, agent_id: str, *, stopped: bool = False) -> None:
    """Tell the chat, once, that its agent is no longer tried. The job stays open in
    Work. ``stopped``: a run that still counts as going ended with its engine."""
    task = canonical_uuid(task_id)
    if task is None:
        return
    with tenant_scope(tenant_id), _cursor() as cur:
        cur.execute(_STATE, (tenant_id, task))
        row = cur.fetchone()
        heard = row and (row["last_id"] or _NO_RUN)
        if not row or row["agent_id"] != agent_id or row["told"] == heard:
            return
        if row["done"] or row["deleted"] or (row["going"] and not stopped):
            return  # how it ended is said elsewhere
        what = "finish" if row["last_id"] else "start on"
        _say(
            tenant_id,
            row["chat_id"],
            f"{row['agent_name']} could not {what} this job. It is still open. {_job_link(task)}",
            kind=ANSWER,
        )
        _heard(cur, tenant_id, task, heard)


def _heard(cur: Any, tenant_id: str, task: str, run_id: str) -> None:
    cur.execute(
        "UPDATE assistant_handoffs SET told_run_id = %s::uuid "
        "WHERE tenant_id = %s AND task_id = %s::uuid",
        (run_id, tenant_id, task),
    )
