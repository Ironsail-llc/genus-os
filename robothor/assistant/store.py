"""One person's chats, projects, saved prompts and preferences.

Every statement names the tenant AND the person. Somebody else's row, another
tenant's and a missing one are the same answer, ``AssistantNotFound``, for
every role: an admin and the tenant owner have no way in. A service token is
nobody, so it has nothing here.

The words of a chat live in ``chat_sessions``/``chat_messages`` under
``agent:assistant:chat:{id}``; the session row exists only while the chat does
(:func:`note_message`, :func:`delete_chat`).
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from psycopg2.extras import RealDictCursor

from robothor.assistant.errors import AssistantInvalid, AssistantNotFound
from robothor.assistant.keys import assistant_session_key, parse_assistant_key
from robothor.db.connection import get_connection, tenant_scope
from robothor.rooms.keys import canonical_uuid
from robothor.views.sources import HUMAN_ROLES

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from robothor.rooms.access import Actor

MAX_NAME = 200
MAX_TEXT = 20_000
MAX_MESSAGE = 100_000
MAX_PAGE = 200
#: How much of a first message becomes the chat's title.
TITLE_CHARS = 80
_SNIPPET_CHARS = 160

_CHAT = (
    "c.id::text AS id, c.title, c.project_id::text AS project_id, c.archived_at, "
    "c.last_message_at, c.created_at, c.updated_at"
)
_RECENT = "COALESCE(c.last_message_at, c.created_at) DESC, c.id"


def _person(actor: Actor) -> tuple[str, str]:
    """``(tenant_id, user_id)`` of a signed-in person; nobody else has chats."""
    user_id = canonical_uuid(actor.user_id)
    if actor.is_service or user_id is None or actor.role not in HUMAN_ROLES:
        raise AssistantNotFound
    return actor.tenant_id, user_id


def _id(value: Any) -> str:
    found = canonical_uuid(value)
    if found is None:
        raise AssistantNotFound
    return found


def _text(value: Any, what: str, limit: int, *, required: bool = False) -> str:
    if not isinstance(value, str):
        raise AssistantInvalid(f"{what} must be text")
    value = value.strip()
    if required and not value:
        raise AssistantInvalid(f"{what} cannot be empty")
    if len(value) > limit:
        raise AssistantInvalid(f"{what} can be {limit} characters at most")
    if "\x00" in value:
        raise AssistantInvalid(f"{what} holds a character that cannot be stored")
    return str(value)


def message_text(value: Any) -> str:
    """What a person may send in a chat."""
    return _text(value, "The message", MAX_MESSAGE, required=True)


def _flag(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise AssistantInvalid(f"{what} must be true or false")
    return value


@contextmanager
def _cursor(*, read_only: bool = False) -> Iterator[Any]:
    with (
        get_connection(read_only=read_only) as conn,
        conn.cursor(cursor_factory=RealDictCursor) as cur,
    ):
        yield cur


def _one(cur: Any, sql: str, params: tuple[Any, ...]) -> dict[str, Any]:
    cur.execute(sql, params)
    row = cur.fetchone()
    if row is None:
        raise AssistantNotFound
    return dict(row)


def _when(value: Any) -> str | None:
    return value.isoformat() if value else None


# ─── chats ───────────────────────────────────────────────────────────────


def _chat_json(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "projectId": row["project_id"],
        "archived": row["archived_at"] is not None,
        "lastMessageAt": _when(row["last_message_at"]),
        "createdAt": _when(row["created_at"]),
        "updatedAt": _when(row["updated_at"]),
    }


def _own_project(cur: Any, tenant: str, user: str, project_id: Any) -> str | None:
    """The project to file a chat under, locked against being deleted meanwhile."""
    if project_id is None:
        return None
    row = _one(
        cur,
        "SELECT id::text AS id FROM assistant_projects "
        "WHERE tenant_id = %s AND user_id = %s::uuid AND id = %s::uuid FOR KEY SHARE",
        (tenant, user, _id(project_id)),
    )
    return str(row["id"])


def list_chats(
    actor: Actor,
    *,
    archived: bool = False,
    project_id: Any = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """The caller's chats, the latest first."""
    tenant, user = _person(actor)
    limit = min(max(limit, 1), MAX_PAGE)
    project = None if project_id is None else _id(project_id)
    with _cursor(read_only=True) as cur:
        cur.execute(
            f"SELECT {_CHAT} FROM assistant_chats c "
            "WHERE c.tenant_id = %s AND c.user_id = %s::uuid "
            "AND (c.archived_at IS NOT NULL) = %s AND (%s::uuid IS NULL OR c.project_id = %s::uuid) "
            f"ORDER BY {_RECENT} LIMIT %s OFFSET %s",
            (tenant, user, archived, project, project, limit + 1, max(offset, 0)),
        )
        rows = cur.fetchall()
    return {"chats": [_chat_json(r) for r in rows[:limit]], "hasMore": len(rows) > limit}


def create_chat(actor: Actor, *, title: Any = "", project_id: Any = None) -> dict[str, Any]:
    tenant, user = _person(actor)
    title = _text(title, "The title", MAX_NAME)
    with _cursor() as cur:
        return _chat_json(
            _one(
                cur,
                "INSERT INTO assistant_chats AS c (tenant_id, user_id, title, project_id) "
                f"VALUES (%s, %s, %s, %s) RETURNING {_CHAT}",
                (tenant, user, title, _own_project(cur, tenant, user, project_id)),
            )
        )


def get_chat(actor: Actor, chat_id: Any) -> dict[str, Any]:
    tenant, user = _person(actor)
    with _cursor(read_only=True) as cur:
        return _chat_json(
            _one(
                cur,
                f"SELECT {_CHAT} FROM assistant_chats c "
                "WHERE c.tenant_id = %s AND c.user_id = %s::uuid AND c.id = %s::uuid",
                (tenant, user, _id(chat_id)),
            )
        )


def update_chat(actor: Actor, chat_id: Any, changes: Mapping[str, Any]) -> dict[str, Any]:
    """Change what ``changes`` names: ``title``, ``projectId`` (None takes it out), ``archived``."""
    tenant, user = _person(actor)
    wanted = _id(chat_id)
    sets = ["updated_at = now()"]
    values: list[Any] = []
    with _cursor() as cur:
        if "title" in changes:
            sets.append("title = %s")
            values.append(_text(changes["title"], "The title", MAX_NAME, required=True))
        if "projectId" in changes:
            sets.append("project_id = %s::uuid")
            values.append(_own_project(cur, tenant, user, changes["projectId"]))
        if "archived" in changes:
            archived = _flag(changes["archived"], "archived")
            sets.append(f"archived_at = {'COALESCE(c.archived_at, now())' if archived else 'NULL'}")
        return _chat_json(
            _one(
                cur,
                f"UPDATE assistant_chats c SET {', '.join(sets)} "
                "WHERE c.tenant_id = %s AND c.user_id = %s::uuid AND c.id = %s::uuid "
                f"RETURNING {_CHAT}",
                (*values, tenant, user, wanted),
            )
        )


def delete_chat(actor: Actor, chat_id: Any) -> None:
    """Delete the chat and every word of it. The chat row goes first: it is what
    a late answer's save has to hold (:func:`note_message`)."""
    from robothor.assistant.actions import forget_chat

    tenant, user = _person(actor)
    with _cursor() as cur:
        row = _one(
            cur,
            "DELETE FROM assistant_chats WHERE tenant_id = %s AND user_id = %s::uuid "
            "AND id = %s::uuid RETURNING id::text AS id",
            (tenant, user, _id(chat_id)),
        )
        cur.execute(
            "DELETE FROM chat_sessions WHERE tenant_id = %s AND session_key = %s",
            (tenant, assistant_session_key(row["id"])),
        )
        forget_chat(cur, tenant, user, row["id"])


def list_messages(
    actor: Actor, chat_id: Any, *, limit: int = 50, before: int | None = None
) -> dict[str, Any]:
    """One page of a chat, oldest first. ``before`` is a message id.

    An answer that asked to change something carries those changes in ``items``,
    after the files it made."""
    from robothor.assistant.actions import shown_under
    from robothor.engine.chat_store import load_history_page

    chat = get_chat(actor, chat_id)
    page = load_history_page(
        assistant_session_key(chat["id"]),
        limit=min(max(limit, 1), MAX_PAGE),
        before=before,
        tenant_id=actor.tenant_id,
    )
    if not page:
        return {"messages": [], "hasMore": False}
    items = shown_under(actor, chat["id"], [m["id"] for m in page["messages"]])
    for message in page["messages"]:
        if message["id"] in items:
            message["items"] = [*message.get("items", []), *items[message["id"]]]
    return page


def failed_question(
    actor: Actor, chat_id: Any, answer_id: Any, *, limit: int
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The question whose answer failed, and up to ``limit`` messages before it.

    Only the chat's last question: what came after one was said knowing that it
    had no answer."""
    from robothor.engine.chat_store import load_history_page

    key = assistant_session_key(get_chat(actor, chat_id)["id"])
    page = load_history_page(key, limit=limit + 2, tenant_id=actor.tenant_id) or {"messages": []}
    said = page["messages"]
    asked = max((i for i, m in enumerate(said) if m["role"] == "user"), default=len(said))
    if not any(str(m["id"]) == str(answer_id) and m.get("failed") for m in said[asked:]):
        raise AssistantInvalid("There is no failed answer here to ask for again.")
    earlier = said[max(0, asked - limit) : asked]
    return said[asked], [
        {name: value for name, value in m.items() if name not in ("id", "timestamp")}
        for m in earlier
    ]


def note_message(cur: Any, tenant_id: str, chat_id: str, said: str | None) -> bool:
    """Mark a chat as just used, inside the transaction that saves a message.

    ``said`` is the person's own text: the first one names an unnamed chat.
    False when the chat is gone, and then nothing may be saved. The row stays
    locked until the save commits, so a delete waits and takes the message too.
    """
    title = " ".join((said or "").split())[:TITLE_CHARS].strip()
    cur.execute(
        "UPDATE assistant_chats SET last_message_at = now(), archived_at = NULL, "
        "title = CASE WHEN title = '' THEN %s ELSE title END "
        "WHERE tenant_id = %s AND id = %s::uuid",
        (title, tenant_id, chat_id),
    )
    return bool(cur.rowcount)


def owner_of_session_key(session_key: Any, tenant_id: str) -> str | None:
    """The ``user_accounts.id`` whose live chat this session key is, read now.

    None for any other key, a deleted chat and another tenant's. Raises when the
    database cannot be read: that is not an answer. Call it off the event loop.
    """
    chat_id = parse_assistant_key(session_key)
    if chat_id is None or session_key != assistant_session_key(chat_id):
        return None
    with tenant_scope(tenant_id), _cursor(read_only=True) as cur:
        cur.execute(
            "SELECT user_id::text AS user_id FROM assistant_chats "
            "WHERE tenant_id = %s AND id = %s::uuid",
            (tenant_id, chat_id),
        )
        row = cur.fetchone()
    return str(row["user_id"]) if row else None


def turn_context(actor: Actor, chat_id: Any) -> dict[str, str]:
    """The instructions an answer in this chat follows: the person's and the project's."""
    tenant, user = _person(actor)
    with _cursor(read_only=True) as cur:
        row = _one(
            cur,
            "SELECT COALESCE(s.instructions, '') AS personal, "
            "COALESCE(p.instructions, '') AS project, COALESCE(p.name, '') AS project_name "
            "FROM assistant_chats c "
            "LEFT JOIN assistant_projects p ON p.tenant_id = c.tenant_id "
            "AND p.user_id = c.user_id AND p.id = c.project_id "
            "LEFT JOIN assistant_preferences s ON s.tenant_id = c.tenant_id "
            "AND s.user_id = c.user_id "
            "WHERE c.tenant_id = %s AND c.user_id = %s::uuid AND c.id = %s::uuid",
            (tenant, user, _id(chat_id)),
        )
    return {
        "personal": row["personal"],
        "project": row["project"],
        "projectName": row["project_name"],
    }


def _snippet(text: str, query: str) -> str:
    """The words around the first match, on one line."""
    flat = " ".join(text.split())
    at = max(flat.lower().find(query.lower()), 0)
    start = max(at - (_SNIPPET_CHARS - len(query)) // 2, 0)
    part = flat[start : start + _SNIPPET_CHARS]
    return ("…" if start else "") + part + ("…" if start + _SNIPPET_CHARS < len(flat) else "")


def search(actor: Actor, query: Any, *, limit: int = 20) -> list[dict[str, Any]]:
    """The caller's chats whose title or words hold ``query``, the latest first."""
    tenant, user = _person(actor)
    query = _text(query, "The search", MAX_NAME, required=True)
    pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    with _cursor(read_only=True) as cur:
        cur.execute(
            f"SELECT {_CHAT}, hit.content FROM assistant_chats c "
            "LEFT JOIN LATERAL ("
            "  SELECT m.message->>'content' AS content FROM chat_sessions s "
            "  JOIN chat_messages m ON m.session_id = s.id "
            "  WHERE s.tenant_id = c.tenant_id "
            "  AND s.session_key = 'agent:assistant:chat:' || c.id::text "
            "  AND m.message->>'role' IN ('user', 'assistant') "
            "  AND m.message->>'content' ILIKE %s ORDER BY m.id DESC LIMIT 1"
            ") hit ON TRUE "
            "WHERE c.tenant_id = %s AND c.user_id = %s::uuid "
            "AND (c.title ILIKE %s OR hit.content IS NOT NULL) "
            f"ORDER BY {_RECENT} LIMIT %s",
            (pattern, tenant, user, pattern, min(max(limit, 1), MAX_PAGE)),
        )
        rows = cur.fetchall()
    from robothor.secrets.redaction import redact

    return [
        {"chat": _chat_json(r), "snippet": _snippet(redact(r["content"] or ""), query)}
        for r in rows
    ]


# ─── projects ────────────────────────────────────────────────────────────


def _project_json(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "instructions": row["instructions"],
        "createdAt": _when(row["created_at"]),
        "updatedAt": _when(row["updated_at"]),
    }


_PROJECT = "id::text AS id, name, instructions, created_at, updated_at"


def list_projects(actor: Actor) -> list[dict[str, Any]]:
    tenant, user = _person(actor)
    with _cursor(read_only=True) as cur:
        cur.execute(
            f"SELECT {_PROJECT} FROM assistant_projects "
            "WHERE tenant_id = %s AND user_id = %s::uuid ORDER BY lower(name), id",
            (tenant, user),
        )
        return [_project_json(r) for r in cur.fetchall()]


def get_project(actor: Actor, project_id: Any) -> dict[str, Any]:
    tenant, user = _person(actor)
    with _cursor(read_only=True) as cur:
        return _project_json(
            _one(
                cur,
                f"SELECT {_PROJECT} FROM assistant_projects "
                "WHERE tenant_id = %s AND user_id = %s::uuid AND id = %s::uuid",
                (tenant, user, _id(project_id)),
            )
        )


def create_project(actor: Actor, *, name: Any, instructions: Any = "") -> dict[str, Any]:
    tenant, user = _person(actor)
    values = (
        tenant,
        user,
        _text(name, "The name", MAX_NAME, required=True),
        _text(instructions, "The instructions", MAX_TEXT),
    )
    with _cursor() as cur:
        return _project_json(
            _one(
                cur,
                "INSERT INTO assistant_projects (tenant_id, user_id, name, instructions) "
                f"VALUES (%s, %s, %s, %s) RETURNING {_PROJECT}",
                values,
            )
        )


def update_project(actor: Actor, project_id: Any, changes: Mapping[str, Any]) -> dict[str, Any]:
    """Change what ``changes`` names: ``name``, ``instructions``."""
    tenant, user = _person(actor)
    wanted = _id(project_id)
    sets = ["updated_at = now()"]
    values: list[Any] = []
    if "name" in changes:
        sets.append("name = %s")
        values.append(_text(changes["name"], "The name", MAX_NAME, required=True))
    if "instructions" in changes:
        sets.append("instructions = %s")
        values.append(_text(changes["instructions"], "The instructions", MAX_TEXT))
    with _cursor() as cur:
        return _project_json(
            _one(
                cur,
                f"UPDATE assistant_projects SET {', '.join(sets)} "
                "WHERE tenant_id = %s AND user_id = %s::uuid AND id = %s::uuid "
                f"RETURNING {_PROJECT}",
                (*values, tenant, user, wanted),
            )
        )


def delete_project(actor: Actor, project_id: Any) -> None:
    """Delete a project and its files. Its chats stay, in no project."""
    tenant, user = _person(actor)
    mine = (tenant, user, _id(project_id))
    with _cursor() as cur:
        _one(
            cur,
            "SELECT 1 FROM assistant_projects "
            "WHERE tenant_id = %s AND user_id = %s::uuid AND id = %s::uuid FOR UPDATE",
            mine,
        )
        cur.execute(
            "UPDATE assistant_chats SET project_id = NULL "
            "WHERE tenant_id = %s AND user_id = %s::uuid AND project_id = %s::uuid",
            mine,
        )
        cur.execute(
            "DELETE FROM assistant_projects "
            "WHERE tenant_id = %s AND user_id = %s::uuid AND id = %s::uuid",
            mine,
        )


# ─── saved prompts ───────────────────────────────────────────────────────


def _prompt_json(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "body": row["body"],
        "createdAt": _when(row["created_at"]),
        "updatedAt": _when(row["updated_at"]),
    }


_PROMPT = "id::text AS id, title, body, created_at, updated_at"


def list_prompts(actor: Actor) -> list[dict[str, Any]]:
    tenant, user = _person(actor)
    with _cursor(read_only=True) as cur:
        cur.execute(
            f"SELECT {_PROMPT} FROM assistant_prompts "
            "WHERE tenant_id = %s AND user_id = %s::uuid ORDER BY lower(title), id",
            (tenant, user),
        )
        return [_prompt_json(r) for r in cur.fetchall()]


def create_prompt(actor: Actor, *, title: Any, body: Any) -> dict[str, Any]:
    tenant, user = _person(actor)
    values = (
        tenant,
        user,
        _text(title, "The title", MAX_NAME, required=True),
        _text(body, "The prompt", MAX_TEXT, required=True),
    )
    with _cursor() as cur:
        return _prompt_json(
            _one(
                cur,
                "INSERT INTO assistant_prompts (tenant_id, user_id, title, body) "
                f"VALUES (%s, %s, %s, %s) RETURNING {_PROMPT}",
                values,
            )
        )


def update_prompt(actor: Actor, prompt_id: Any, changes: Mapping[str, Any]) -> dict[str, Any]:
    """Change what ``changes`` names: ``title``, ``body``."""
    tenant, user = _person(actor)
    wanted = _id(prompt_id)
    sets = ["updated_at = now()"]
    values: list[Any] = []
    if "title" in changes:
        sets.append("title = %s")
        values.append(_text(changes["title"], "The title", MAX_NAME, required=True))
    if "body" in changes:
        sets.append("body = %s")
        values.append(_text(changes["body"], "The prompt", MAX_TEXT, required=True))
    with _cursor() as cur:
        return _prompt_json(
            _one(
                cur,
                f"UPDATE assistant_prompts SET {', '.join(sets)} "
                "WHERE tenant_id = %s AND user_id = %s::uuid AND id = %s::uuid "
                f"RETURNING {_PROMPT}",
                (*values, tenant, user, wanted),
            )
        )


def delete_prompt(actor: Actor, prompt_id: Any) -> None:
    tenant, user = _person(actor)
    with _cursor() as cur:
        _one(
            cur,
            "DELETE FROM assistant_prompts "
            "WHERE tenant_id = %s AND user_id = %s::uuid AND id = %s::uuid RETURNING 1",
            (tenant, user, _id(prompt_id)),
        )


# ─── preferences ─────────────────────────────────────────────────────────


def get_preferences(actor: Actor) -> dict[str, Any]:
    """The caller's preferences; a change waits for an OK until they say otherwise."""
    tenant, user = _person(actor)
    with _cursor(read_only=True) as cur:
        cur.execute(
            "SELECT instructions, confirm_changes FROM assistant_preferences "
            "WHERE tenant_id = %s AND user_id = %s::uuid",
            (tenant, user),
        )
        row = cur.fetchone() or {"instructions": "", "confirm_changes": True}
    return {"instructions": row["instructions"], "confirmChanges": row["confirm_changes"]}


def update_preferences(
    actor: Actor, *, instructions: Any = None, confirm_changes: Any = None
) -> dict[str, Any]:
    """Change what is given; None leaves a preference as it is."""
    tenant, user = _person(actor)
    if instructions is not None:
        instructions = _text(instructions, "The instructions", MAX_TEXT)
    if confirm_changes is not None:
        confirm_changes = _flag(confirm_changes, "confirmChanges")
    with _cursor() as cur:
        row = _one(
            cur,
            "INSERT INTO assistant_preferences AS p "
            "(tenant_id, user_id, instructions, confirm_changes) "
            "VALUES (%s, %s, COALESCE(%s, ''), COALESCE(%s, TRUE)) "
            "ON CONFLICT (tenant_id, user_id) DO UPDATE SET "
            "instructions = COALESCE(%s, p.instructions), "
            "confirm_changes = COALESCE(%s, p.confirm_changes), updated_at = now() "
            "RETURNING instructions, confirm_changes",
            (tenant, user, instructions, confirm_changes, instructions, confirm_changes),
        )
    return {"instructions": row["instructions"], "confirmChanges": row["confirm_changes"]}
