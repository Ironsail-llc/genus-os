"""Giving a job from a private chat to an agent.

The job is a CRM task like any other: the company sees it in Work, the agent
works on it under its own account, and its answer comes back to the chat. The
task holds the words the person looked over and sent. Which chat they came from
is in ``assistant_handoffs`` alone, so nothing the agent is given, its run
included, leads back to the chat or to the person's own connections.

The engine starts the agent from the same ``crm:task.assigned`` event as every
assignment (``robothor/engine/hooks.py``), whether or not its manifest asks for
that event: :func:`job_for` says which tasks a person handed over.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

from robothor.assistant.errors import AssistantInvalid, AssistantUnavailable
from robothor.assistant.keys import assistant_session_key
from robothor.assistant.store import MAX_TEXT, _cursor, _person, _text, get_chat
from robothor.db.connection import tenant_scope
from robothor.rooms.keys import canonical_uuid

if TYPE_CHECKING:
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


def _sent(row: dict[str, Any], text: str) -> dict[str, Any]:
    """The hand-off as the chat's sheet shows it."""
    return {
        "kind": "handoff",
        "id": row["id"],
        "title": f"For {row['agent_name']}",
        "agentId": row["agent_id"],
        "text": text,
        "files": [],
        "status": "sent",
        "taskId": row["task_id"],
    }


_ROW = (
    "h.id::text AS id, h.chat_id::text AS chat_id, h.task_id::text AS task_id, "
    "h.agent_id, h.agent_name"
)


def _claim(row: dict[str, Any]) -> dict[str, Any] | None:
    """Write the hand-off down; the one already sent under its id, if there is one."""
    with _cursor() as cur:
        cur.execute(
            "INSERT INTO assistant_handoffs "
            "(tenant_id, id, user_id, chat_id, task_id, agent_id, agent_name) "
            "VALUES (%(tenant_id)s, %(id)s, %(user_id)s, %(chat_id)s, %(task_id)s, "
            "%(agent_id)s, %(agent_name)s) ON CONFLICT (tenant_id, id) DO NOTHING RETURNING 1",
            row,
        )
        if cur.fetchone():
            return None
        cur.execute(
            f"SELECT {_ROW}, (SELECT t.body FROM crm_tasks t WHERE t.tenant_id = h.tenant_id "
            "AND t.id = h.task_id) AS body FROM assistant_handoffs h "
            "WHERE h.tenant_id = %(tenant_id)s AND h.id = %(id)s "
            "AND h.user_id = %(user_id)s AND h.chat_id = %(chat_id)s",
            row,
        )
        earlier = cur.fetchone()
    if earlier is None:
        raise AssistantInvalid("This job cannot be sent from here.")
    return _sent(earlier, earlier["body"] or "")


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
    )


def hand_off(
    actor: Actor, chat_id: Any, *, agent_id: str, agent_name: str, text: Any, handoff_id: Any = None
) -> dict[str, Any]:
    """Give ``text``, and nothing else, to an agent. The caller has checked that the
    person may use that agent. One ``handoff_id`` is sent once, however often asked."""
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
    earlier = _claim(row)
    if earlier is not None:
        return earlier
    try:
        started = _start(row, text)
    except BaseException:
        _forget(row)
        raise
    if not started:
        _forget(row)
        raise AssistantUnavailable("The job could not be sent. Try again in a moment.")
    sent = _sent(row, text)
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


def task_changed(tenant_id: str, task_id: str) -> None:
    """Tell the chat how the job ended, once it has. Called for every task."""
    task = canonical_uuid(task_id)
    if task is None:
        return
    with tenant_scope(tenant_id), _cursor() as cur:
        cur.execute(
            # The last run's own words: a resolution keeps only the start of them.
            f"SELECT {_ROW}, t.deleted_at, COALESCE("
            "(SELECT r.output_text FROM agent_runs r WHERE r.tenant_id = h.tenant_id "
            "AND r.task_id = h.task_id AND r.parent_run_id IS NULL AND r.status = 'completed' "
            "ORDER BY r.created_at DESC LIMIT 1), t.resolution, '') AS answer "
            "FROM assistant_handoffs h "
            "JOIN crm_tasks t ON t.tenant_id = h.tenant_id AND t.id = h.task_id "
            "WHERE h.tenant_id = %s AND h.task_id = %s::uuid AND h.answered_at IS NULL "
            "AND (t.status = 'DONE' OR t.deleted_at IS NOT NULL) FOR UPDATE OF h",
            (tenant_id, task),
        )
        row = cur.fetchone()
        if row is None:
            return
        text = f"{row['agent_name']} has finished. {_job_link(task)}\n\n{row['answer']}".strip()
        if row["deleted_at"]:
            text = f"The job for {row['agent_name']} was deleted in Work."
        _say(tenant_id, row["chat_id"], text, kind=ANSWER)
        cur.execute(
            "UPDATE assistant_handoffs SET answered_at = now() "
            "WHERE tenant_id = %s AND task_id = %s::uuid",
            (tenant_id, task),
        )


def could_not_finish(tenant_id: str, task_id: str) -> None:
    """Tell the chat that the agent was tried and failed. The job stays open in Work."""
    task = canonical_uuid(task_id)
    if task is None:
        return
    with tenant_scope(tenant_id), _cursor(read_only=True) as cur:
        cur.execute(
            f"SELECT {_ROW} FROM assistant_handoffs h "
            "WHERE h.tenant_id = %s AND h.task_id = %s::uuid AND h.answered_at IS NULL",
            (tenant_id, task),
        )
        row = cur.fetchone()
    if row:
        text = f"{row['agent_name']} could not finish this job. It is still open. {_job_link(task)}"
        _say(tenant_id, row["chat_id"], text, kind=ANSWER)
