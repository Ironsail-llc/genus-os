"""What the Assistant did, or asks to do, as a person in their own apps.

One row an action (migration 217). It is the record the person reads, and for a
change also the one copy of what they were shown and said yes to.

**Once.** A change goes ``waiting -> approved -> running -> done | failed |
unknown``, each step one UPDATE that names the state it leaves, committed before
anything is sent. A second click finds nothing waiting. A process that died
leaves ``approved`` or ``running`` behind: once the set has been still for longer
than any call can take, those read as not done and not known, and nothing picks
them up again.

Blocking; call off the event loop. Every statement names the tenant and the person.
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import groupby
from typing import TYPE_CHECKING, Any

from psycopg2.extras import RealDictCursor

from robothor.assistant import shown
from robothor.assistant.errors import AssistantInvalid, AssistantNotFound
from robothor.assistant.store import _id, _person
from robothor.db.connection import get_connection, tenant_scope

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from robothor.connections.service import Account
    from robothor.rooms.access import Actor

#: A set nobody has touched for this long has no process working on it. Longer
#: than one change can take (``connections.tools.CALL_SECONDS``).
STILL_SECONDS = 300
_ANSWER_CHARS = 2000
#: How many earlier changes the next answer is told about.
_TOLD = 20
_NOT_REACHED = "Genus stopped before it came to this one. It was not done."

_COLUMNS = (
    "id::text AS id, set_id::text AS set_id, message_id, connector, app, account, tool, label, reads, "
    "arguments, state, answer, touched_at, "
    "max(touched_at) OVER (PARTITION BY set_id) "
    f"< clock_timestamp() - interval '{STILL_SECONDS} seconds' AS still"
)
_MINE = "tenant_id = %s AND user_id = %s::uuid"


@dataclass(frozen=True)
class Asked:
    """Where an action comes from: one answer in one person's own chat."""

    tenant_id: str
    user_id: str
    chat_id: str
    run_id: str


@contextmanager
def _cursor(tenant_id: str) -> Iterator[Any]:
    with (
        tenant_scope(tenant_id),
        get_connection() as conn,
        conn.cursor(cursor_factory=RealDictCursor) as cur,
    ):
        yield cur


def _rows(cur: Any) -> list[dict[str, Any]]:
    """The rows as they are now, the left-behind ones included."""
    rows = [dict(row) for row in cur.fetchall()]
    for row in rows:
        if row.pop("still"):
            if row["state"] == "running":
                row["state"] = "unknown"
            elif row["state"] == "approved":
                row |= {"state": "failed", "answer": _NOT_REACHED}
    return rows


def _sets(rows: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Rows that are already in order, set by set."""
    return [list(group) for _, group in groupby(rows, key=lambda row: row["set_id"])]


def _storable(text: str) -> str:
    return text.replace("\x00", "").encode("utf-8", "replace").decode()[:_ANSWER_CHARS]


def begin(
    asked: Asked,
    connector: str,
    app: str,
    account: Account,
    tool: str,
    label: str,
    arguments: dict[str, Any],
    *,
    reads: bool,
    state: str = "running",
) -> str:
    """Record an action. ``AssistantNotFound`` when the chat is gone."""
    kind = "look" if reads else f"{tool}:{state}"
    set_id = uuid.uuid5(
        uuid.NAMESPACE_URL, f"{asked.run_id}:{connector}:{account.connected_at}:{kind}"
    )
    with _cursor(asked.tenant_id) as cur:
        cur.execute(
            "INSERT INTO assistant_actions (tenant_id, user_id, chat_id, set_id, connector, app, "
            "account, connected_at, tool, label, reads, arguments, state) "
            "SELECT c.tenant_id, c.user_id, c.id, %s::uuid, %s, %s, %s, %s::timestamptz, "
            "%s, %s, %s, %s::json, %s "
            "FROM assistant_chats c "
            "WHERE c.tenant_id = %s AND c.user_id = %s::uuid AND c.id = %s::uuid FOR KEY SHARE "
            "RETURNING id::text AS id",
            (
                str(set_id), connector, app, account.label, account.connected_at,
                tool, label, reads, json.dumps(arguments), state,
                asked.tenant_id, asked.user_id, asked.chat_id,
            ),
        )  # fmt: skip
        found = cur.fetchone()
    if found is None:
        raise AssistantNotFound
    return str(found["id"])


def may_have_been_made(asked: Asked, connector: str, tool: str, arguments: dict[str, Any]) -> bool:
    """Whether this very change was sent for the answer being written, and nothing
    says how it went: its answer was lost, or could not be written down."""
    with _cursor(asked.tenant_id) as cur:
        cur.execute(
            f"SELECT arguments FROM assistant_actions WHERE {_MINE} AND chat_id = %s::uuid "
            "AND message_id IS NULL AND connector = %s AND tool = %s "
            "AND state IN ('running', 'unknown')",
            (asked.tenant_id, asked.user_id, asked.chat_id, connector, tool),
        )
        return any(row["arguments"] == arguments for row in cur.fetchall())


def finish(tenant_id: str, action_id: str, state: str, answer: str) -> None:
    """How a running action went. Its words are kept only while its chat is."""
    with _cursor(tenant_id) as cur:
        cur.execute(
            "UPDATE assistant_actions SET state = %s, touched_at = clock_timestamp(), "
            "answer = CASE WHEN chat_id IS NOT NULL THEN %s END "
            "WHERE tenant_id = %s AND id = %s::uuid AND state = 'running'",
            (state, _storable(answer), tenant_id, action_id),
        )


def drop_unshown(actor: Actor, chat_id: str) -> None:
    """Before a new answer: forget what an answer that broke off never showed."""
    mine = (*_person(actor), _id(chat_id))
    unshown = f"{_MINE} AND chat_id = %s::uuid AND message_id IS NULL AND NOT reads"
    with _cursor(actor.tenant_id) as cur:
        cur.execute(f"DELETE FROM assistant_actions WHERE {unshown} AND state = 'waiting'", mine)
        cur.execute(f"UPDATE assistant_actions SET message_id = 0 WHERE {unshown}", mine)


def show_under(actor: Actor, chat_id: str, message_id: int) -> list[dict[str, Any]]:
    """Put this answer's changes under it. Only now can they be decided."""
    with _cursor(actor.tenant_id) as cur:
        cur.execute(
            f"UPDATE assistant_actions SET message_id = %s WHERE {_MINE} "
            "AND chat_id = %s::uuid AND message_id IS NULL AND NOT reads",
            (message_id, *_person(actor), _id(chat_id)),
        )
    return shown_under(actor, chat_id, [message_id]).get(message_id, [])


def shown_under(
    actor: Actor, chat_id: str, message_ids: Sequence[int]
) -> dict[int, list[dict[str, Any]]]:
    """The change sets under each of these answers."""
    with _cursor(actor.tenant_id) as cur:
        cur.execute(
            f"SELECT {_COLUMNS} FROM assistant_actions WHERE {_MINE} AND chat_id = %s::uuid "
            "AND message_id = ANY(%s) ORDER BY min(seq) OVER (PARTITION BY set_id), seq",
            (*_person(actor), _id(chat_id), list(message_ids)),
        )
        rows = _rows(cur)
    found: dict[int, list[dict[str, Any]]] = {}
    for group in _sets(rows):
        found.setdefault(group[0]["message_id"], []).append(shown.change_set(group))
    return found


def told(actor: Actor, chat_id: str) -> str:
    """The latest changes in this chat and how they went, for the model."""
    with _cursor(actor.tenant_id) as cur:
        cur.execute(
            f"SELECT {_COLUMNS} FROM assistant_actions WHERE {_MINE} AND chat_id = %s::uuid "
            "AND message_id IS NOT NULL ORDER BY seq DESC LIMIT %s",
            (*_person(actor), _id(chat_id), _TOLD),
        )
        return shown.for_model(_rows(cur)[::-1])


def a_set(actor: Actor, chat_id: str, set_id: Any) -> list[dict[str, Any]]:
    """The rows of one shown set. ``AssistantNotFound`` when it is not theirs."""
    with _cursor(actor.tenant_id) as cur:
        cur.execute(
            f"SELECT {_COLUMNS} FROM assistant_actions WHERE {_MINE} AND chat_id = %s::uuid "
            "AND set_id = %s::uuid AND message_id IS NOT NULL ORDER BY seq",
            (*_person(actor), _id(chat_id), _id(set_id)),
        )
        rows = _rows(cur)
    if not rows:
        raise AssistantNotFound
    return rows


def decide(actor: Actor, chat_id: str, set_id: Any, chosen: Sequence[str] | None) -> bool:
    """Approve ``chosen`` and skip the rest, or cancel all (None). Returns whether
    there is now something to do; a set that was decided before stays as it was."""
    mine = (*_person(actor), _id(chat_id), _id(set_id))
    this = f"{_MINE} AND chat_id = %s::uuid AND set_id = %s::uuid AND message_id IS NOT NULL"
    with _cursor(actor.tenant_id) as cur:
        cur.execute(
            f"SELECT id::text AS id FROM assistant_actions WHERE {this} ORDER BY seq FOR UPDATE",
            mine,
        )
        ids = {row["id"] for row in cur.fetchall()}
        if not ids:
            raise AssistantNotFound
        if chosen is not None and not (chosen and ids.issuperset(chosen)):
            raise AssistantInvalid("Choose which of these changes to make")
        cur.execute(
            "UPDATE assistant_actions SET touched_at = clock_timestamp(), state = CASE "
            "WHEN %s THEN 'cancelled' WHEN id::text = ANY(%s) THEN 'approved' ELSE 'skipped' END "
            f"WHERE {this} AND state = 'waiting'",
            (chosen is None, list(chosen or ()), *mine),
        )
        return bool(cur.rowcount) and chosen is not None


def next_approved(actor: Actor, set_id: str) -> dict[str, Any] | None:
    """Take the next approved change of a set, to make it now. None when there is
    none, or when the set has been still so long that it was given up."""
    with _cursor(actor.tenant_id) as cur:
        cur.execute(
            "UPDATE assistant_actions SET state = 'running', touched_at = clock_timestamp() "
            f"WHERE {_MINE} AND state = 'approved' AND id = ("
            f"SELECT id FROM assistant_actions WHERE {_MINE} AND set_id = %s::uuid "
            "AND state = 'approved' ORDER BY seq LIMIT 1 FOR UPDATE) AND EXISTS ("
            f"SELECT 1 FROM assistant_actions WHERE {_MINE} AND set_id = %s::uuid AND touched_at "
            f"> clock_timestamp() - interval '{STILL_SECONDS} seconds') "
            "RETURNING id::text AS id, connector, app, account, connected_at, tool, arguments",
            (*_person(actor), *_person(actor), set_id, *_person(actor), set_id),
        )
        row = cur.fetchone()
    return dict(row) if row else None


def activity(actor: Actor, *, limit: int = 50) -> list[dict[str, Any]]:
    """What was done under this person's name, the latest first."""
    mine = _person(actor)
    with _cursor(actor.tenant_id) as cur:
        cur.execute(
            f"SELECT {_COLUMNS} FROM assistant_actions WHERE {_MINE} AND set_id IN ("
            f"SELECT set_id FROM assistant_actions WHERE {_MINE} "
            "AND state NOT IN ('waiting', 'skipped', 'cancelled') "
            "GROUP BY set_id ORDER BY max(touched_at) DESC LIMIT %s) ORDER BY set_id, seq",
            (*mine, *mine, limit),
        )
        rows = [r for r in _rows(cur) if r["state"] in ("done", "failed", "unknown")]
    return sorted((shown.deed(g) for g in _sets(rows)), key=lambda d: d["at"], reverse=True)


def forget_chat(cur: Any, tenant_id: str, user_id: str, chat_id: str) -> None:
    """Inside the transaction that deletes a chat: what was not done goes with it,
    what was done stays without its words."""
    chat = (tenant_id, user_id, chat_id)
    cur.execute(
        f"DELETE FROM assistant_actions WHERE {_MINE} AND chat_id = %s::uuid "
        "AND state IN ('waiting', 'approved', 'skipped', 'cancelled')",
        chat,
    )
    cur.execute(
        "UPDATE assistant_actions SET chat_id = NULL, message_id = NULL, arguments = '{}', "
        f"answer = NULL WHERE {_MINE} AND chat_id = %s::uuid",
        chat,
    )
