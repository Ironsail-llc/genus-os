"""The files of one person's private chats and projects.

Bound to the tenant and the person like everything in :mod:`.store`: somebody
else's file and a missing one are the same ``AssistantNotFound``. The bytes are
in the row (migration 218), so they go with the chat, the project or the file,
and no agent's file tool can reach them.

A file is added before the message it goes with is sent. :func:`attach` then
makes it the chat's. One that was never sent is deleted a day later.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import psycopg2

from robothor.assistant.errors import AssistantInvalid, AssistantTooLarge
from robothor.assistant.keys import assistant_session_key
from robothor.assistant.reading import read_start, storable
from robothor.assistant.store import _cursor, _id, _one, _own_project, _person, _when
from robothor.rooms.keys import canonical_uuid

if TYPE_CHECKING:
    from collections.abc import Mapping

    from robothor.rooms.access import Actor

MAX_FILE_BYTES = 25 * 1024 * 1024
#: Files that go with one message.
MAX_MESSAGE_FILES = 20
#: Files one chat or one project holds.
MAX_FILES = 100
#: Everything one person keeps.
MAX_STORED_BYTES = 1024 * 1024 * 1024
MAX_NAME = 200

#: What a name may end in: a dot and a few letters, without a space.
_ENDING = re.compile(r"\.[^.\s]{1,19}$")
_TYPE = re.compile(r"[\w.+-]{1,100}/[\w.+-]{1,100}")
_FILE = "f.id::text AS id, f.name, f.type, f.size, f.state, f.detail, f.created_at, " + (
    "f.project_id::text AS project_id"
)


def _mb(size: int) -> str:
    return f"{size // (1024 * 1024)} MB"


def too_large() -> AssistantTooLarge:
    return AssistantTooLarge(f"A file can be {_mb(MAX_FILE_BYTES)} at most.")


def clean_name(given: str) -> str:
    """The name alone: no folder, no line break, nothing that hides its ending."""
    name = re.split(r"[/\\]", given)[-1]
    name = re.sub(r"\s+", " ", name)
    name = "".join(c for c in name if not unicodedata.category(c).startswith("C")).strip()
    found = _ENDING.search(name)
    ending = found[0] if found else ""
    return name.removesuffix(ending)[: MAX_NAME - len(ending)] + ending or "file"


def _file_json(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "type": row["type"],
        "size": row["size"],
        "state": row["state"],
        "detail": row["detail"],
        "projectId": row["project_id"],
        "preview": row.get("preview"),
        "createdAt": _when(row["created_at"]),
    }


def _one_at_a_time(cur: Any, mine: tuple[str, str]) -> None:
    """Hold the person's other uploads until this one is counted."""
    cur.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"assistant_files:{mine}",)
    )


def _room_for(cur: Any, mine: tuple[str, str], new: int, **place: str | None) -> None:
    """Refuse ``new`` more files where there are as many as there may be."""
    for column, where in place.items():
        if where is None:
            continue
        cur.execute(
            "SELECT count(*) AS n FROM assistant_files "
            f"WHERE tenant_id = %s AND user_id = %s::uuid AND {column} = %s::uuid",
            (*mine, where),
        )
        if cur.fetchone()["n"] + new > MAX_FILES:
            what = "chat" if column == "chat_id" else "project"
            raise AssistantInvalid(f"A {what} can hold {MAX_FILES} files at most.")


def _insert(cur: Any, mine: tuple[str, str], values: dict[str, Any], data: bytes) -> dict[str, Any]:
    cur.execute(
        "SELECT coalesce(sum(size), 0) AS used FROM assistant_files "
        "WHERE tenant_id = %s AND user_id = %s::uuid",
        mine,
    )
    if cur.fetchone()["used"] + len(data) > MAX_STORED_BYTES:
        raise AssistantInvalid(
            f"Your files take up {_mb(MAX_STORED_BYTES)}, which is the most. Delete some first."
        )
    _room_for(cur, mine, 1, chat_id=values.get("chat_id"), project_id=values.get("project_id"))
    start = values.pop("start")
    row = {
        **values,
        "tenant_id": mine[0],
        "user_id": mine[1],
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "data": psycopg2.Binary(data),
        "state": start.state,
        "detail": start.detail,
        "preview": json.dumps(start.preview) if start.preview else None,
    }
    return _file_json(
        _one(
            cur,
            f"INSERT INTO assistant_files AS f ({', '.join(row)}) "
            f"VALUES ({', '.join(['%s'] * len(row))}) RETURNING {_FILE}, f.preview",
            tuple(row.values()),
        )
    )


def _check(name: str, mime: str, data: bytes) -> dict[str, Any]:
    if not data:
        raise AssistantInvalid("The file is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise too_large()
    name = clean_name(name)
    known = mime if _TYPE.fullmatch(mime) else "application/octet-stream"
    return {"name": name, "type": known, "start": read_start(data, name)}


def add_file(
    actor: Actor, *, name: str, data: bytes, mime: str = "", project_id: Any = None
) -> dict[str, Any]:
    """Keep a file the person added: a project's, or for a message to be sent."""
    mine = _person(actor)
    if project_id is not None:
        with _cursor() as cur:  # before the reading, which takes time
            _own_project(cur, *mine, project_id)
    values = _check(name, mime, data)
    with _cursor() as cur:
        _one_at_a_time(cur, mine)
        cur.execute(
            "DELETE FROM assistant_files WHERE tenant_id = %s AND chat_id IS NULL "
            "AND project_id IS NULL AND created_at < now() - interval '1 day'",
            (mine[0],),
        )
        values["project_id"] = _own_project(cur, *mine, project_id)
        return _insert(cur, mine, values, data)


def _own_chat(cur: Any, mine: tuple[str, str], chat_id: Any, lock: str = "") -> dict[str, Any]:
    return _one(
        cur,
        "SELECT id::text AS id, project_id::text AS project_id FROM assistant_chats "
        f"WHERE tenant_id = %s AND user_id = %s::uuid AND id = %s::uuid {lock}",
        (*mine, _id(chat_id)),
    )


def add_made_file(
    actor: Actor, chat_id: Any, *, name: str, mime: str, data: bytes
) -> dict[str, Any]:
    """Keep a file the Assistant made, as part of the answer being written."""
    mine = _person(actor)
    with _cursor(read_only=True) as cur:
        _own_chat(cur, mine, chat_id)
    values = _check(name, mime, data)
    with _cursor() as cur:
        _one_at_a_time(cur, mine)
        chat = _own_chat(cur, mine, chat_id, "FOR KEY SHARE")["id"]
        cur.execute(
            "SELECT coalesce(max(m.id), 0) AS id FROM chat_messages m "
            "JOIN chat_sessions s ON s.id = m.session_id "
            "WHERE s.tenant_id = %s AND s.session_key = %s AND m.message->>'role' = 'user'",
            (mine[0], assistant_session_key(chat)),
        )
        values |= {"chat_id": chat, "answers": cur.fetchone()["id"]}
        return _insert(cur, mine, values, data)


def files_made(actor: Actor, chat_id: Any, message_id: int) -> list[dict[str, str]]:
    """The files made while answering a message, as the screen opens them."""
    with _cursor(read_only=True) as cur:
        cur.execute(
            "SELECT id::text AS id, name FROM assistant_files WHERE tenant_id = %s "
            "AND user_id = %s::uuid AND chat_id = %s::uuid AND answers = %s "
            "ORDER BY created_at, id",
            (*_person(actor), _id(chat_id), message_id),
        )
        return [{"kind": "file", "id": r["id"], "title": r["name"]} for r in cur.fetchall()]


def attach(actor: Actor, chat_id: Any, file_ids: Any) -> list[dict[str, Any]]:
    """Make files the person added part of this chat; sending them again is fine."""
    mine = _person(actor)
    ids = [canonical_uuid(i) for i in file_ids] if isinstance(file_ids, list) else [None]
    wanted = list(dict.fromkeys(i for i in ids if i))
    if len(wanted) > MAX_MESSAGE_FILES:
        raise AssistantInvalid(f"A message can carry {MAX_MESSAGE_FILES} files at most.")
    with _cursor() as cur:
        _one_at_a_time(cur, mine)
        chat = _own_chat(cur, mine, chat_id, "FOR KEY SHARE")["id"]
        cur.execute(
            f"SELECT {_FILE}, f.chat_id::text AS chat_id FROM assistant_files f "
            "WHERE f.tenant_id = %s AND f.user_id = %s::uuid AND f.id = ANY(%s::uuid[]) "
            "AND f.project_id IS NULL AND (f.chat_id IS NULL OR f.chat_id = %s::uuid) FOR UPDATE",
            (*mine, wanted, chat),
        )
        found = {r["id"]: r for r in cur.fetchall()}
        if None in ids or len(found) < len(wanted):
            raise AssistantInvalid("A file of this message is no longer there. Add it again.")
        new = [i for i in wanted if found[i]["chat_id"] is None]
        _room_for(cur, mine, len(new), chat_id=chat)
        cur.execute(
            "UPDATE assistant_files SET chat_id = %s::uuid "
            "WHERE tenant_id = %s AND user_id = %s::uuid AND id = ANY(%s::uuid[])",
            (chat, *mine, new),
        )
    return [_file_json(found[i]) for i in wanted]


def get_file(actor: Actor, file_id: Any) -> dict[str, Any]:
    with _cursor(read_only=True) as cur:
        return _file_json(
            _one(
                cur,
                f"SELECT {_FILE}, f.preview FROM assistant_files f "
                "WHERE f.tenant_id = %s AND f.user_id = %s::uuid AND f.id = %s::uuid",
                (*_person(actor), _id(file_id)),
            )
        )


def download(actor: Actor, file_id: Any) -> tuple[str, bytes]:
    """The file's name and its bytes."""
    with _cursor(read_only=True) as cur:
        row = _one(
            cur,
            "SELECT name, data FROM assistant_files "
            "WHERE tenant_id = %s AND user_id = %s::uuid AND id = %s::uuid",
            (*_person(actor), _id(file_id)),
        )
    return row["name"], bytes(row["data"])


def delete_file(actor: Actor, file_id: Any) -> None:
    with _cursor() as cur:
        _one(
            cur,
            "DELETE FROM assistant_files "
            "WHERE tenant_id = %s AND user_id = %s::uuid AND id = %s::uuid RETURNING 1",
            (*_person(actor), _id(file_id)),
        )


def _listed(cur: Any, mine: tuple[str, str], chat: str | None, project: str | None) -> list[Any]:
    cur.execute(
        f"SELECT {_FILE} FROM assistant_files f WHERE f.tenant_id = %s AND f.user_id = %s::uuid "
        "AND (f.chat_id = %s::uuid OR f.project_id = %s::uuid) ORDER BY f.created_at, f.id",
        (*mine, chat, project),
    )
    return [_file_json(r) for r in cur.fetchall()]


def list_files(actor: Actor, *, chat_id: Any = None, project_id: Any = None) -> list[Any]:
    """A chat's own files, or a project's, the oldest first. Without previews."""
    mine = _person(actor)
    if (chat_id is None) == (project_id is None):
        raise AssistantInvalid("Say which chat or which project.")
    with _cursor(read_only=True) as cur:
        if chat_id is not None:
            return _listed(cur, mine, _own_chat(cur, mine, chat_id)["id"], None)
        _one(
            cur,
            "SELECT 1 FROM assistant_projects "
            "WHERE tenant_id = %s AND user_id = %s::uuid AND id = %s::uuid",
            (*mine, _id(project_id)),
        )
        return _listed(cur, mine, None, _id(project_id))


def files_in_reach(actor: Actor, chat_id: Any) -> list[dict[str, Any]]:
    """What an answer in this chat may read: the chat's files and its project's."""
    mine = _person(actor)
    with _cursor(read_only=True) as cur:
        chat = _own_chat(cur, mine, chat_id)
        return _listed(cur, mine, chat["id"], chat["project_id"])


@dataclass(frozen=True)
class OpenFile:
    id: str
    name: str
    data: bytes
    #: Text of scanned pages read before, by page number.
    scans: dict[int, str]


def open_file(actor: Actor, chat_id: Any, file_id: Any) -> OpenFile:
    """One of the files an answer in this chat may read, with its bytes."""
    with _cursor(read_only=True) as cur:
        row = _one(
            cur,
            "SELECT f.id::text AS id, f.name, f.data, f.scans FROM assistant_files f "
            "JOIN assistant_chats c ON c.tenant_id = f.tenant_id AND c.user_id = f.user_id "
            "AND (c.id = f.chat_id OR c.project_id = f.project_id) "
            "WHERE f.tenant_id = %s AND f.user_id = %s::uuid AND c.id = %s::uuid "
            "AND f.id = %s::uuid",
            (*_person(actor), _id(chat_id), _id(file_id)),
        )
    scans = {int(page): text for page, text in row["scans"].items()}
    return OpenFile(row["id"], row["name"], bytes(row["data"]), scans)


def keep_scans(actor: Actor, file_id: str, pages: dict[int, str]) -> None:
    """Remember what scanned pages say, so that a page is read once."""
    kept = {str(page): storable(text) for page, text in pages.items()}
    with _cursor() as cur:
        cur.execute(
            "UPDATE assistant_files SET scans = scans || %s::jsonb "
            "WHERE tenant_id = %s AND user_id = %s::uuid AND id = %s::uuid",
            (json.dumps(kept), *_person(actor), _id(file_id)),
        )
