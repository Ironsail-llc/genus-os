"""
Persistent chat session store — PostgreSQL DAL for conversation history.

Stores chat sessions (metadata + model override) and individual messages
as JSONB (LangChain pattern). In-memory dicts in telegram.py and chat.py
remain the hot path; this module provides durability across engine restarts.

All DB writes are fire-and-forget via async wrappers. Reads happen once
at startup via load_all_sessions().
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar

from psycopg2.extras import RealDictCursor

from robothor.constants import DEFAULT_TENANT
from robothor.db.connection import get_connection
from robothor.engine.chat_history import StoredHistory
from robothor.engine.sanitize import sanitize_log
from robothor.memory.vector_tuning import apply_hnsw_session

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from datetime import datetime

    from robothor.auth.deps import AuthContext
    from robothor.engine.chat_history import HistoryRead
    from robothor.engine.models import PlanState

logger = logging.getLogger(__name__)

#: How long an un-pinned, unreferenced chat turn is kept (lifecycle step 10).
#: Conversation segments, which copy the turns, are kept no longer.
CHAT_TURN_TTL_DAYS = 90


# ── Sync functions (called from async wrappers via run_in_executor) ──


def upsert_session(
    session_key: str,
    channel: str = "telegram",
    model_override: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> int:
    """Create or update a session row. Returns the session id."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            INSERT INTO chat_sessions (tenant_id, session_key, channel, model_override)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (tenant_id, session_key) DO UPDATE SET
                last_active_at = NOW(),
                model_override = COALESCE(%s, chat_sessions.model_override)
            RETURNING id
            """,
            (tenant_id, session_key, channel, model_override, model_override),
        )
        row = cur.fetchone()
        conn.commit()
        return int(row["id"])


def open_chat_session(session_key: str, *, channel: str, tenant_id: str) -> int | None:
    """Reserve an empty session before starting a turn. A competing opener wins."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO chat_sessions (tenant_id, session_key, channel)
                VALUES (%s, %s, %s)
                ON CONFLICT (tenant_id, session_key) DO NOTHING
                RETURNING id
                """,
                (tenant_id, session_key, channel),
            )
            row = cur.fetchone()
        conn.commit()
        return int(row[0]) if row else None


#: The fields on an attachment row the OPERATOR authors. They are the same
#: class as the message body and get the same treatment.
#:
#: ``caption`` is the obvious one. ``name`` and ``original_name`` are here
#: because the operator chooses the filename too, and a file sent as
#: ``ghp_….txt`` put the token into the JSONB in the clear while the identical
#: string in the caption or the body was scrubbed (review M10).
#:
#: A list, so the next field added to the row is one line here — and the
#: covering test is parametrised over this same class of field so that adding
#: one without adding it here fails.
_OPERATOR_AUTHORED = ("caption", "name", "original_name")


def _redact_captions(extras: dict[str, Any] | None) -> dict[str, Any] | None:
    """A copy of *extras* with every operator-authored attachment string scrubbed.

    An attachment's ``caption`` is the operator's own words — the same class as
    the message body, and subject to the same rule. Without this, a credential
    pasted as a photo caption was written to ``chat_messages.message``
    unredacted while the identical text in the body was scrubbed, which is the
    cross-branch gap the hostile review flagged. The filename is the same class
    and is covered too; see ``_OPERATOR_AUTHORED``.

    Copies rather than edits in place: the caller still holds those dicts (the
    intake logs them, the album buffer keeps them), and a persistence function
    that reached back into them would be changing data it does not own.

    **``path`` is deliberately NOT redacted, and that limits what this is
    worth.** Paths, sizes and Telegram ids are the record every reader
    downstream relies on — the Helm chat UI reads the path back — and a
    redactor let loose on them would eat the feature while protecting nothing.
    A file named after a credential therefore still has that credential in the
    row, inside ``path``. Scrubbing ``name`` is consistency with the rest of
    the turn, not elimination; the elimination is that the file itself is
    quarantined and no tool will open it.
    """
    if not extras:
        return extras
    rows = extras.get("attachments")
    if not isinstance(rows, list):
        return extras

    from robothor.secrets.redaction import redact

    cleaned = []
    for row in rows:
        if not isinstance(row, dict):
            cleaned.append(row)
            continue
        scrubbed = {
            field: redact(row[field])
            for field in _OPERATOR_AUTHORED
            if isinstance(row.get(field), str) and row[field]
        }
        cleaned.append({**row, **scrubbed} if scrubbed else row)
    return {**extras, "attachments": cleaned}


def build_user_extras(
    *,
    user_message_id: str | None = None,
    reply_ctx: dict[str, Any] | None = None,
    attachments: list[dict[str, Any]] | None = None,
    sender_telegram_id: str | None = None,
) -> dict[str, Any] | None:
    """The additive JSONB fields recorded on one inbound user turn, or None.

    Three separate facts about the same message, and none of them belongs in
    the text: the platform message id (so a later reply resolves against a real
    row), the fleet message this one replies to, and the FILES that arrived with
    it. ``None`` when there is nothing to add, which is what keeps a plain text
    turn's payload byte-identical to what it was before any of this.

    Here rather than in ``engine/telegram.py``, where it started: it is pure, it
    decides the shape of ``chat_messages.message``, and this module is the one
    that writes that column. (The decomposition ratchet asked for the move —
    ``telegram.py`` was two lines over its cap — and this is where it belonged
    anyway. A second inbound channel would otherwise have grown its own copy.)
    """
    if not (user_message_id or reply_ctx or attachments or sender_telegram_id):
        return None
    extras: dict[str, Any] = {}
    if attachments:
        # The attachment row shape, recorded BESIDE the text rather than
        # embedded in it: the prompt is prose the model rewrites, the JSONB is
        # the record every reader downstream relies on.
        extras["attachments"] = list(attachments)
    if user_message_id:
        extras["telegram_message_id"] = user_message_id
    if sender_telegram_id:
        # Who sent it: conversation memory takes a turn as the chat owner's
        # own words only when its sender is proven to be the owner.
        extras["sender_telegram_id"] = str(sender_telegram_id)
    if reply_ctx:
        extras["replies_to"] = {
            "platform_message_id": str(reply_ctx.get("platform_message_id", "")),
            "author_agent_id": reply_ctx.get("author_agent_id", ""),
            "author_display_name": reply_ctx.get("author_display_name", ""),
            "chat_message_id": reply_ctx.get("chat_message_id"),
        }
    return extras


def with_sender(
    extras: dict[str, Any] | None, *, user_id: Any, is_service: bool = False
) -> dict[str, Any] | None:
    """A webchat turn's verified sender and whether it came from a service."""
    if not user_id and not is_service:
        return extras
    return {
        **(extras or {}),
        **({"sender_user_id": str(user_id)} if user_id else {}),
        **({"sender_is_service": True} if is_service else {}),
    }


def plan_request_sender(plan: PlanState) -> dict[str, Any] | None:
    """Attribute the original words to their writer, regardless of who approved."""
    if plan.request_service_id is not None:
        return with_sender(None, user_id=plan.request_service_id, is_service=True)
    return plan.request_room_author


def service_sender(
    auth: AuthContext, extras: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Preserve service provenance without inferring authorship from a plan approval."""
    if not getattr(auth, "is_service", False):
        return extras
    return with_sender(extras, user_id=auth.user_id, is_service=True)


@contextlib.contextmanager
def _room_turn_editions(tenant_id: str, session_key: str) -> Iterator[list[str]]:
    """Editions the running room turn published, to stamp on the reply saved now.

    Taken from the turn's ``RoomRun`` carrier (``robothor.rooms.run_context``)
    when it names this tenant and session; empty for any other session or
    outside a room scope, so a turn that never saved leaves nothing for a
    later one. If the save fails they go back on the carrier for the retry.
    The assistant message carries the last one as ``edition_id`` so history
    can re-render it."""
    from robothor.rooms.run_context import current_room_run

    run = current_room_run()
    if run is None or run.tenant_id != tenant_id or run.session_key != session_key:
        yield []
        return
    taken = run.take_published()
    try:
        yield taken
    except BaseException:
        run.restore_published(taken)
        raise


def _stamp_room_editions(cur: Any, tenant_id: str, edition_ids: list[str], message_id: int) -> None:
    from robothor.rooms.editions import stamp_turn_message

    stamp_turn_message(cur, tenant_id, edition_ids, message_id)


def save_exchange(
    session_key: str,
    user_content: str,
    assistant_content: str,
    channel: str = "telegram",
    model_override: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
    user_extras: dict[str, Any] | None = None,
    assistant_extras: dict[str, Any] | None = None,
    user_at: datetime | None = None,
    *,
    source_read: HistoryRead | None = None,
) -> list[int]:
    """Upsert session + insert user and assistant messages in one transaction.

    ``user_extras``/``assistant_extras`` are additive JSONB fields merged into
    the message payload (e.g. ``{"telegram_message_id": "123", "replies_to":
    {...}}``). Used by the channel-bus reply-context path to preserve thread
    information on inbound turns.

    Returns the inserted chat_messages ids (order: [user_id, assistant_id])
    so the async caller can schedule embedding without re-querying.

    ``user_at`` is when the user's message arrived. Both rows are written when
    the reply finishes, so without it the prompt is stored at the reply's
    time; ``None`` keeps the database clock for both.
    """
    # Redacted at the door, not at each caller.
    #
    # `chat_messages` outlives the session, is exported into support bundles,
    # and is read by `backfill_chat_embeddings` — which sends the text to an
    # embedding model. The operator pastes a credential into Telegram; without
    # this it lands in all three. Round 1 fixed the webchat call site and
    # missed telegram.py, telegram_plan_mode.py, ide.py and
    # channels/webchat.py, which is what a per-caller fix buys you: a list, and
    # the entry that gets forgotten is the one that matters.
    from robothor.engine.chat_history import history_read
    from robothor.secrets.redaction import redact

    user_content = redact(user_content)
    assistant_content = redact(assistant_content)
    # The extras carry one more piece of OPERATOR text: an attachment's caption.
    # Everything else in there is machine-made — paths, sizes, Telegram ids —
    # and running a redactor over the lot would risk eating the record the Helm
    # chat UI reads while protecting nothing. Same door, same rule, narrowest
    # possible reach.
    user_extras = _redact_captions(user_extras)
    assistant_extras = _redact_captions(assistant_extras)

    with _room_turn_editions(tenant_id, session_key) as edition_ids, get_connection() as conn:
        if edition_ids:
            assistant_extras = {**(assistant_extras or {}), "edition_id": edition_ids[-1]}
        cur = conn.cursor(cursor_factory=RealDictCursor)

        # Upsert session
        cur.execute(
            """
            INSERT INTO chat_sessions (tenant_id, session_key, channel, model_override, message_count)
            VALUES (%s, %s, %s, %s, 2)
            ON CONFLICT (tenant_id, session_key) DO UPDATE SET
                last_active_at = NOW(),
                message_count = chat_sessions.message_count + 2,
                model_override = COALESCE(%s, chat_sessions.model_override)
            RETURNING id, memory_revision
            """,
            (tenant_id, session_key, channel, model_override, model_override),
        )
        session = cur.fetchone()
        session_id = session["id"]
        read = source_read or history_read(tenant_id, session_key)
        if read is not None and (read.tenant_id, read.session_key, read.session_id) != (
            tenant_id,
            session_key,
            session_id,
        ):
            conn.rollback()
            return []
        stale = read is not None and read.revision != session["memory_revision"]

        # Insert both messages
        inserted_ids: list[int] = []
        for role, content, extras, at in [
            ("user", user_content, user_extras, user_at),
            ("assistant", assistant_content, assistant_extras, None),
        ]:
            payload: dict[str, Any] = {"role": role, "content": content}
            if extras:
                payload.update(extras)
            cur.execute(
                """
                INSERT INTO chat_messages (session_id, message, created_at, memory_withdrawn_at)
                VALUES (%s, %s::jsonb, COALESCE(%s::timestamptz, NOW()),
                        CASE WHEN %s THEN NOW() END)
                RETURNING id
                """,
                (session_id, json.dumps(payload), at, stale and role == "assistant"),
            )
            inserted_ids.append(int(cur.fetchone()["id"]))

        if edition_ids:
            _stamp_room_editions(cur, tenant_id, edition_ids, inserted_ids[1])
        conn.commit()
        return inserted_ids


def save_message(
    session_key: str,
    role: str,
    content: str,
    channel: str = "telegram",
    tenant_id: str = DEFAULT_TENANT,
    extras: dict[str, Any] | None = None,
) -> int | None:
    """Save a single message (used for system injections). Returns the message id.

    ``extras`` are additive fields merged into the stored message (a workspace
    email receipt carries ``kind`` and ``receipt``). A message with extras is
    not the turn's reply, so it never takes the turn's published editions.

    Redacted for the reason ``save_exchange`` is: this writes ``chat_messages``,
    which outlives the session, reaches support bundles, and is read by
    ``backfill_chat_embeddings`` — so a credential here is a credential sent to
    an embedding model.
    """
    from robothor.secrets.redaction import redact

    content = redact(content)
    payload: dict[str, Any] = {**(extras or {}), "role": role, "content": content}
    # An assistant turn carries the editions its turn published; a turn with its
    # own extras (a receipt) is not that turn's answer and takes none.
    take = role == "assistant" and extras is None
    turn: contextlib.AbstractContextManager[list[str]] = (
        _room_turn_editions(tenant_id, session_key) if take else contextlib.nullcontext([])
    )
    with turn as edition_ids, get_connection() as conn:
        if edition_ids:
            payload["edition_id"] = edition_ids[-1]
        cur = conn.cursor(cursor_factory=RealDictCursor)

        cur.execute(
            """
            INSERT INTO chat_sessions (tenant_id, session_key, channel, message_count)
            VALUES (%s, %s, %s, 1)
            ON CONFLICT (tenant_id, session_key) DO UPDATE SET
                last_active_at = NOW(),
                message_count = chat_sessions.message_count + 1
            RETURNING id
            """,
            (tenant_id, session_key, channel),
        )
        session_id = cur.fetchone()["id"]

        cur.execute(
            """
            INSERT INTO chat_messages (session_id, message)
            VALUES (%s, %s::jsonb)
            RETURNING id
            """,
            (session_id, json.dumps(payload)),
        )
        message_id = int(cur.fetchone()["id"])
        if edition_ids:
            _stamp_room_editions(cur, tenant_id, edition_ids, message_id)

        conn.commit()
        return message_id


def save_channel_surface(
    session_key: str,
    content: str,
    author_agent_id: str,
    author_display_name: str = "",
    surfaced_from_run_id: str | None = None,
    channel: str = "telegram",
    tenant_id: str = DEFAULT_TENANT,
) -> int | None:
    """Persist a fleet agent's outbound message as an assistant turn in the
    named session, with credentials redacted out of it.

    A worker that echoes a credential into a message surfaced to the operator
    lands it in ``chat_messages`` and from there in the embedding pipeline —
    the same door as ``save_exchange``, reached by a different caller.

    Used by the channel bus: any agent that delivers to the
    channel dual-writes the output into main's canonical session so main has
    full visibility on its next run.

    The JSONB shape is intentionally richer than save_message: it carries
    author_agent_id, display name, and the source run id so history rendering
    can label the turn as `[@devops-manager] ...` when it reaches the LLM.

    Returns the chat_messages.id for the caller to record in channel_message_map.
    """
    from robothor.secrets.redaction import redact

    content = redact(content)
    payload: dict[str, Any] = {
        "role": "assistant",
        "content": content,
        "author_agent_id": author_agent_id,
        "origin": "channel_bus",
    }
    if author_display_name:
        payload["author_display_name"] = author_display_name
    if surfaced_from_run_id:
        payload["surfaced_from_run_id"] = surfaced_from_run_id

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)

        cur.execute(
            """
            INSERT INTO chat_sessions (tenant_id, session_key, channel, message_count)
            VALUES (%s, %s, %s, 1)
            ON CONFLICT (tenant_id, session_key) DO UPDATE SET
                last_active_at = NOW(),
                message_count = chat_sessions.message_count + 1
            RETURNING id
            """,
            (tenant_id, session_key, channel),
        )
        session_id = cur.fetchone()["id"]

        cur.execute(
            """
            INSERT INTO chat_messages (session_id, message)
            VALUES (%s, %s::jsonb)
            RETURNING id
            """,
            (session_id, json.dumps(payload)),
        )
        message_id = int(cur.fetchone()["id"])

        conn.commit()
        return message_id


def load_session(
    session_key: str,
    limit: int = 20,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any]:
    """Load messages + model_override for one session.

    Returns {"history": [...], "model_override": str|None} or empty dict if not found.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)

        cur.execute(
            """
            SELECT s.id, s.model_override
            FROM chat_sessions s
            WHERE s.tenant_id = %s AND s.session_key = %s
            """,
            (tenant_id, session_key),
        )
        session_row = cur.fetchone()
        if not session_row:
            return {}

        cur.execute(
            """
            SELECT message
            FROM chat_messages
            WHERE session_id = %s
            ORDER BY id DESC  -- write order; created_at can interleave overlapping turns
            LIMIT %s
            """,
            (session_row["id"], limit),
        )
        rows = cur.fetchall()

        # Reverse to chronological order (fetched DESC for LIMIT)
        messages = [row["message"] for row in reversed(rows)]

        return {
            "history": StoredHistory(session_row["id"], messages),
            "model_override": session_row["model_override"],
        }


#: One page of a session's history, newest first. The session is found first
#: (a scalar subquery) so the page is read by ``(session_id, id)`` (migration
#: 175) instead of walking every session's messages by id.
HISTORY_PAGE_SQL = """
    SELECT m.id, m.message, m.created_at
    FROM chat_messages m
    WHERE m.session_id = (
        SELECT s.id FROM chat_sessions s WHERE s.tenant_id = %s AND s.session_key = %s
    )
      AND (%s::bigint IS NULL OR m.id < %s)
    ORDER BY m.id DESC
    LIMIT %s OFFSET %s
"""


def load_history_page(
    session_key: str,
    *,
    limit: int,
    offset: int = 0,
    before: int | None = None,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any] | None:
    """One page of a session's stored history, oldest first, with each row's time.

    ``before`` is a ``chat_messages.id`` cursor: the page ends just before it,
    which stays stable while new turns are appended. ``offset`` skips that many
    rows back from the cursor (or from the newest row). One row beyond ``limit``
    is fetched to answer ``hasMore`` without a COUNT.

    Each message is the stored payload plus ``id`` and ``timestamp`` (ISO 8601,
    the row's ``created_at``). ``None`` when the page has no rows at all.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            HISTORY_PAGE_SQL,
            (tenant_id, session_key, before, before, limit + 1, offset),
        )
        rows = cur.fetchall()
    if not rows:
        return None
    # Redacted on the way OUT as well: rows written before the store redacted
    # on the way in still hold credentials, and a rule added since applies to
    # old rows too. The in-memory path gets this from ChatHistory; this one
    # reads the store directly, so it does it here.
    from robothor.secrets.redaction import redact_message

    page = rows[:limit]
    messages = [
        {
            **redact_message(row["message"]),
            "id": row["id"],
            "timestamp": row["created_at"].isoformat(),
        }
        for row in reversed(page)
    ]
    return {"messages": messages, "hasMore": len(rows) > limit}


def load_all_sessions(
    limit_per_session: int = 20,
    ttl_days: int = 7,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, dict[str, Any]]:
    """Load all active sessions with their messages.

    Returns {session_key: {"history": [...], "model_override": str|None}}.
    Used at startup to populate in-memory caches. ``id`` breaks ``created_at``
    ties: a turn and its reply are written in one transaction and share it.
    """
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)

        # Get active sessions within TTL
        cur.execute(
            """
            SELECT id, session_key, model_override, plan_state
            FROM chat_sessions
            WHERE tenant_id = %s
              AND last_active_at >= NOW() - INTERVAL '%s days'
            ORDER BY last_active_at DESC
            """,
            (tenant_id, ttl_days),
        )
        sessions = cur.fetchall()

        if not sessions:
            return {}

        result: dict[str, dict[str, Any]] = {}

        for sess in sessions:
            cur.execute(
                """
                SELECT message
                FROM chat_messages
                WHERE session_id = %s
                ORDER BY id DESC  -- write order; created_at can interleave overlapping turns
                LIMIT %s
                """,
                (sess["id"], limit_per_session),
            )
            rows = cur.fetchall()
            messages = [row["message"] for row in reversed(rows)]

            data: dict[str, Any] = {
                "history": StoredHistory(sess["id"], messages),
                "model_override": sess["model_override"],
            }
            if sess.get("plan_state"):
                data["plan_state"] = sess["plan_state"]
            result[sess["session_key"]] = data

        return result


def load_model_history_if_withdrawn(
    session_key: str,
    *,
    limit: int,
    tenant_id: str = DEFAULT_TENANT,
    refresh: bool = False,
) -> tuple[HistoryRead, list[dict[str, Any]] | None] | None:
    """Return a version stamp and only current rows after a withdrawal."""
    from robothor.engine.chat_history import HistoryRead

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        # Read the stamp and its messages in one PostgreSQL snapshot. A
        # concurrent clear or withdrawal between statements could otherwise
        # pair the new rows with an old stamp authorizing a local retry.
        cur.execute(
            """
            SELECT s.id AS session_id, s.memory_revision, recent.*
            FROM chat_sessions s
            LEFT JOIN LATERAL (
                SELECT m.id, m.message
                FROM chat_messages m
                WHERE m.session_id = s.id AND m.memory_withdrawn_at IS NULL
                  AND (s.memory_revision <> 0 OR %s)
                ORDER BY m.id DESC LIMIT %s
            ) recent ON TRUE
            WHERE s.tenant_id = %s AND s.session_key = %s
            ORDER BY recent.id DESC
            """,
            (refresh, limit, tenant_id, session_key),
        )
        snapshot = cur.fetchall()
        if not snapshot:
            return None
        # The outer join preserves the generation even for a zero-row read.
        session = snapshot[0]
        read = HistoryRead(
            tenant_id, session_key, session["session_id"], session["memory_revision"]
        )
        if not read.revision and not refresh:
            return read, None
        return read, [row["message"] for row in reversed(snapshot) if row["id"] is not None]


def load_model_session(
    session_key: str,
    limit: int = 20,
    tenant_id: str = DEFAULT_TENANT,
    *,
    reserve_channel: str | None = None,
) -> dict[str, Any]:
    """Read visible history. A persistent writer also needs an id on its first turn."""
    safe = load_model_history_if_withdrawn(
        session_key, limit=limit, tenant_id=tenant_id, refresh=True
    )
    if safe is None:
        if reserve_channel is not None:
            from robothor.engine.chat_history import HistoryRead

            sid = open_chat_session(session_key, channel=reserve_channel, tenant_id=tenant_id)
            if sid is not None:
                return {"history": [], "read": HistoryRead(tenant_id, session_key, sid, 0)}
        return {"history": []}
    read, rows = safe
    return {"history": rows or [], "read": read}


def clear_session(
    session_key: str,
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Delete a session and its messages (CASCADE). Returns True if a row was deleted."""
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            DELETE FROM chat_sessions
            WHERE tenant_id = %s AND session_key = %s
            """,
            (tenant_id, session_key),
        )
        conn.commit()
        return bool(cur.rowcount > 0)


def update_model_override(
    session_key: str,
    model_id: str | None,
    tenant_id: str = DEFAULT_TENANT,
) -> None:
    """Update just the model_override column on an existing session."""
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE chat_sessions
            SET model_override = %s, last_active_at = NOW()
            WHERE tenant_id = %s AND session_key = %s
            """,
            (model_id, tenant_id, session_key),
        )
        conn.commit()


def save_plan_state(
    session_key: str,
    plan_dict: dict[str, Any],
    tenant_id: str = DEFAULT_TENANT,
) -> None:
    """Persist plan state JSONB to the chat_sessions row."""
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE chat_sessions
            SET plan_state = %s::jsonb, last_active_at = NOW()
            WHERE tenant_id = %s AND session_key = %s
            """,
            (json.dumps(plan_dict), tenant_id, session_key),
        )
        if cur.rowcount == 0:
            # Session row doesn't exist yet — upsert it
            cur.execute(
                """
                INSERT INTO chat_sessions (tenant_id, session_key, channel, plan_state)
                VALUES (%s, %s, 'telegram', %s::jsonb)
                ON CONFLICT (tenant_id, session_key) DO UPDATE SET
                    plan_state = EXCLUDED.plan_state,
                    last_active_at = NOW()
                """,
                (tenant_id, session_key, json.dumps(plan_dict)),
            )
        conn.commit()


def clear_plan_state(
    session_key: str,
    tenant_id: str = DEFAULT_TENANT,
) -> None:
    """Clear plan state (set to NULL) on the chat_sessions row."""
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE chat_sessions
            SET plan_state = NULL, last_active_at = NOW()
            WHERE tenant_id = %s AND session_key = %s
            """,
            (tenant_id, session_key),
        )
        conn.commit()


def load_plan_state(
    session_key: str,
    tenant_id: str = DEFAULT_TENANT,
) -> dict[str, Any] | None:
    """Load plan state from DB. Returns the dict or None if not found/empty."""
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT plan_state
            FROM chat_sessions
            WHERE tenant_id = %s AND session_key = %s
              AND plan_state IS NOT NULL
            """,
            (tenant_id, session_key),
        )
        row = cur.fetchone()
        if row and row["plan_state"]:
            result: dict[str, Any] = row["plan_state"]
            return result
        return None


def cleanup_stale_sessions(ttl_days: int = 7) -> int:
    """Delete sessions idle longer than the TTL. Returns how many were deleted.

    A session that backs a room (a shared thread, ``robothor.rooms``) is never
    deleted: the thread is company-owned and people come back to it.
    """
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            DELETE FROM chat_sessions s
            WHERE s.last_active_at < NOW() - INTERVAL '%s days'
              AND NOT EXISTS (
                  SELECT 1 FROM rooms r
                  WHERE r.tenant_id = s.tenant_id AND r.session_key = s.session_key
              )
            """,
            (ttl_days,),
        )
        count = int(cur.rowcount)
        conn.commit()
        return count


# ── Async wrappers (fire-and-forget from event loops) ──

_WriteResult = TypeVar("_WriteResult")


@dataclass(slots=True)
class _PendingWrites:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    count: int = 0


_ordered_writes: dict[tuple[asyncio.AbstractEventLoop, str, str], _PendingWrites] = {}


async def _run_ordered_write(
    session_key: str, tenant_id: str, write: Callable[[], _WriteResult]
) -> _WriteResult:
    """Serialize writes in the order they reach the store on this event loop.

    Cancellation can remove a queued write. Once admitted, only the executor
    completion releases its place, even if the waiting task is cancelled.
    """
    loop = asyncio.get_running_loop()
    key = (loop, tenant_id, session_key)
    queue = _ordered_writes.setdefault(key, _PendingWrites())
    queue.count += 1

    def leave() -> None:
        queue.count -= 1
        if not queue.count:
            del _ordered_writes[key]

    try:
        await queue.lock.acquire()
    except BaseException:
        leave()
        raise

    def settled(done: asyncio.Future[_WriteResult] | None) -> None:
        queue.lock.release()
        leave()
        if done is not None and not done.cancelled():
            done.exception()  # The caller may have stopped waiting at shutdown.

    try:
        future = loop.run_in_executor(None, write)
    except BaseException:
        settled(None)
        raise
    future.add_done_callback(settled)
    return await asyncio.shield(future)


async def save_exchange_async(
    session_key: str,
    user_content: str,
    assistant_content: str,
    channel: str = "telegram",
    model_override: str | None = None,
    tenant_id: str = DEFAULT_TENANT,
    user_extras: dict[str, Any] | None = None,
    assistant_extras: dict[str, Any] | None = None,
    user_at: datetime | None = None,
) -> list[int] | None:
    """Non-blocking wrapper around save_exchange. Logs warning on failure.

    Returns the inserted chat_messages ids ``[user_id, assistant_id]`` so
    callers that need to link downstream writes (e.g. the channel bus
    linking a platform_message_id to the assistant row) can do so without
    a follow-up SELECT. Returns ``None`` on failure.

    Also schedules background embedding of the inserted turns for verbatim
    retrieval via search_chat_turns().
    """
    caller = contextvars.copy_context()
    try:
        inserted_ids = await _run_ordered_write(
            session_key,
            tenant_id,
            # The caller's context: a room turn's carrier reaches the save.
            lambda: caller.run(
                save_exchange,
                session_key,
                user_content,
                assistant_content,
                channel=channel,
                model_override=model_override,
                tenant_id=tenant_id,
                user_extras=user_extras,
                assistant_extras=assistant_extras,
                user_at=user_at,
            ),
        )
    except Exception as e:
        logger.warning("Failed to persist chat exchange for %s: %s", sanitize_log(session_key), e)
        return None

    if inserted_ids:
        texts = [user_content, assistant_content]
        asyncio.create_task(_embed_turns(inserted_ids, texts))
        # After the commit, so the indexer reads the turn it is indexing.
        from robothor.engine.task_registry import get_task_registry

        get_task_registry().spawn(
            _index_segments(session_key, tenant_id),
            name=f"segment-index:{session_key}",
        )

    return inserted_ids


async def _index_segments(session_key: str, tenant_id: str) -> None:
    """Background task: fold the session's new turns into conversation segments.

    Best-effort — a failure is logged and never reaches the turn; the next
    saved exchange retries the same turns (``robothor.memory.segments``).
    """
    try:
        from robothor.memory.segments import index_conversation

        await index_conversation(session_key, tenant_id=tenant_id)
    except Exception as e:
        logger.warning(
            "conversation segment indexing failed for %s: %s: %s",
            sanitize_log(session_key),
            type(e).__name__,
            e,
        )


async def _embed_turns(message_ids: list[int], texts: list[str]) -> None:
    """Background task: embed chat turns and store the vectors.

    Best-effort — failures are logged but never propagate. Embeddings are
    batched in one Ollama call for efficiency.
    """
    if not message_ids:
        return
    loop = asyncio.get_running_loop()

    def _eligible() -> set[int]:
        with get_connection() as conn:
            cur = conn.cursor(cursor_factory=RealDictCursor)
            cur.execute(
                "SELECT id FROM chat_messages WHERE id = ANY(%s) AND memory_withdrawn_at IS NULL",
                (message_ids,),
            )
            return {int(row["id"]) for row in cur.fetchall()}

    try:
        eligible = await loop.run_in_executor(None, _eligible)
    except Exception as exc:
        logger.warning("chat turn embedding eligibility failed: %s", type(exc).__name__)
        return
    pairs = [(mid, text) for mid, text in zip(message_ids, texts, strict=True) if mid in eligible]
    if not pairs:
        return
    message_ids, texts = [mid for mid, _ in pairs], [text for _, text in pairs]
    try:
        from robothor.llm import ollama as llm_client

        embeddings = await llm_client.get_embeddings_batch_async(texts)
    except Exception as e:
        logger.warning("chat turn embedding failed: %s", e)
        return

    try:

        def _update() -> None:
            with get_connection() as conn:
                cur = conn.cursor()
                for mid, emb in zip(message_ids, embeddings, strict=True):
                    if emb is None:
                        continue
                    cur.execute(
                        """
                        UPDATE chat_messages
                        SET embedding = %s, embedded_at = NOW()
                        WHERE id = %s AND memory_withdrawn_at IS NULL
                        """,
                        (emb, mid),
                    )
                conn.commit()

        await loop.run_in_executor(None, _update)
    except Exception as e:
        logger.warning("chat turn embedding persist failed: %s", e)


async def backfill_chat_embeddings(limit: int = 100) -> int:
    """Embed chat_messages rows whose embedding was never persisted.

    Both save paths can leave ``embedded_at IS NULL`` rows behind: the async
    path's fire-and-forget ``_embed_turns`` task dies on process restart, and
    the scheduler's sync ``save_exchange`` never schedules embedding at all.
    This sweep (run periodically from the daemon watchdog) picks up the
    newest *limit* unembedded rows so recent turns become searchable first.

    Best-effort: returns 0 and leaves rows untouched when the database or
    the embedding service is unavailable — the next sweep retries.

    Returns the number of rows embedded.
    """
    loop = asyncio.get_running_loop()

    def _fetch() -> list[dict[str, Any]]:
        with get_connection() as conn:
            cur = conn.cursor(cursor_factory=RealDictCursor)
            cur.execute(
                """
                SELECT id, message
                FROM chat_messages
                WHERE embedded_at IS NULL AND memory_withdrawn_at IS NULL
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            return list(cur.fetchall())

    try:
        rows = await loop.run_in_executor(None, _fetch)
    except Exception as e:
        logger.warning("chat embedding backfill: fetch failed: %s", e)
        return 0
    if not rows:
        return 0

    ids: list[int] = []
    texts: list[str] = []
    for row in rows:
        message = row.get("message") or {}
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            content = json.dumps(content) if content is not None else ""
        ids.append(int(row["id"]))
        texts.append(content)

    try:
        from robothor.llm import ollama as llm_client

        embeddings = await llm_client.get_embeddings_batch_async(texts)
    except Exception as e:
        logger.warning("chat embedding backfill: embedding service unavailable, skipping: %s", e)
        return 0

    def _update() -> int:
        updated = 0
        with get_connection() as conn:
            cur = conn.cursor()
            for mid, emb in zip(ids, embeddings, strict=True):
                if emb is None:
                    continue
                cur.execute(
                    """
                    UPDATE chat_messages
                    SET embedding = %s, embedded_at = NOW()
                    WHERE id = %s AND memory_withdrawn_at IS NULL
                    """,
                    (emb, mid),
                )
                updated += 1
            conn.commit()
        return updated

    try:
        return await loop.run_in_executor(None, _update)
    except Exception as e:
        logger.warning("chat embedding backfill: persist failed: %s", e)
        return 0


def search_chat_turns(
    query_embedding: list[float],
    limit: int = 5,
    tenant_id: str = DEFAULT_TENANT,
    room_ids: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """Vector search over embedded chat turns scoped to a tenant.

    A session that backs a workspace (``agent:{agent}:room:{id}``) is searched
    only when its room id is in ``room_ids``, the workspaces the caller can
    access; with none passed, no workspace is searched. Fails closed: the
    room is read from the key's shape, so a session whose room is gone is
    still left out.

    Returns list of {id, role, content, similarity, created_at, session_key}.
    """
    from robothor.rooms.keys import canonical_uuid

    allowed = sorted({c for c in (canonical_uuid(r) for r in room_ids or ()) if c})
    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        apply_hnsw_session(cur)
        cur.execute(
            """
            SELECT m.id, m.message, m.created_at,
                   s.session_key,
                   1 - (m.embedding <=> %s::vector) AS similarity
            FROM chat_messages m
            JOIN chat_sessions s ON s.id = m.session_id
            WHERE s.tenant_id = %s
              AND m.embedding IS NOT NULL
              AND m.memory_withdrawn_at IS NULL
              AND (split_part(s.session_key, ':', 3) <> 'room'
                   OR split_part(s.session_key, ':', 4) = ANY(%s::text[]))
            ORDER BY m.embedding <=> %s::vector
            LIMIT %s
            """,
            (query_embedding, tenant_id, allowed, query_embedding, limit),
        )
        rows = cur.fetchall()

    out: list[dict[str, Any]] = []
    for r in rows:
        msg = r["message"] if isinstance(r["message"], dict) else json.loads(r["message"])
        out.append(
            {
                "id": r["id"],
                "role": msg.get("role", "?"),
                "content": msg.get("content", ""),
                "similarity": r["similarity"],
                "created_at": r["created_at"],
                "session_key": r["session_key"],
                "source": "chat_turn",
            }
        )
    return out


def cleanup_stale_chat_turns(days: int = 90, tenant_id: str | None = None) -> int:
    """Delete chat turns older than N days that are (a) not pinned and
    (b) not referenced by any memory_facts.source_content (distilled facts
    always survive). Returns number of turns deleted.

    ``tenant_id`` bounds the sweep to one tenant — nightly maintenance MUST
    pass it explicitly so multi-tenant instances don't delete every tenant's
    data on every run. When ``None`` (manual one-off GC), sweeps globally.

    ``chat_messages`` carries no tenant column of its own — tenancy lives on
    ``chat_sessions`` and is reached through ``session_id``. Filtering the
    messages table directly on ``tenant_id`` raised UndefinedColumn on every
    run, and the nightly caller logged it as a warning, so this TTL pruned
    nothing at all. Keep the join; there is no column to short-circuit to.

    The NOT EXISTS filter is bounded by tenant + a min-length guard so the
    O(N·M) LIKE scan only fires on substantive messages and stays inside
    the current tenant's fact pool.
    """
    with get_connection() as conn:
        cur = conn.cursor()
        if tenant_id is None:
            cur.execute(
                """
                DELETE FROM chat_messages
                WHERE created_at < NOW() - make_interval(days := %s)
                  AND pinned = FALSE
                  AND length(message->>'content') > 0
                  AND NOT EXISTS (
                      SELECT 1 FROM memory_facts f
                      WHERE f.source_content IS NOT NULL
                        AND length(message->>'content') > 20
                        AND f.source_content LIKE '%%' || (message->>'content') || '%%'
                  )
                """,
                (days,),
            )
        else:
            cur.execute(
                """
                DELETE FROM chat_messages
                WHERE session_id IN (
                          SELECT id FROM chat_sessions WHERE tenant_id = %s
                      )
                  AND created_at < NOW() - make_interval(days := %s)
                  AND pinned = FALSE
                  AND length(message->>'content') > 0
                  AND NOT EXISTS (
                      SELECT 1 FROM memory_facts f
                      WHERE f.tenant_id = %s
                        AND f.source_content IS NOT NULL
                        AND length(message->>'content') > 20
                        AND f.source_content LIKE '%%' || (message->>'content') || '%%'
                  )
                """,
                (tenant_id, days, tenant_id),
            )
        count = int(cur.rowcount)
        conn.commit()
        return count


async def save_message_async(
    session_key: str,
    role: str,
    content: str,
    channel: str = "telegram",
    tenant_id: str = DEFAULT_TENANT,
) -> None:
    """Non-blocking wrapper around save_message."""
    caller = contextvars.copy_context()
    try:
        await _run_ordered_write(
            session_key,
            tenant_id,
            # The caller's context: a room turn's carrier reaches the save.
            lambda: caller.run(
                save_message,
                session_key,
                role,
                content,
                channel=channel,
                tenant_id=tenant_id,
            ),
        )
    except Exception as e:
        logger.warning("Failed to persist chat message for %s: %s", sanitize_log(session_key), e)


async def save_channel_surface_async(
    session_key: str,
    content: str,
    author_agent_id: str,
    author_display_name: str = "",
    surfaced_from_run_id: str | None = None,
    channel: str = "telegram",
    tenant_id: str = DEFAULT_TENANT,
) -> int | None:
    """Non-blocking wrapper around save_channel_surface. Returns chat_messages.id
    so the caller can populate channel_message_map."""
    try:
        return await _run_ordered_write(
            session_key,
            tenant_id,
            lambda: save_channel_surface(
                session_key,
                content,
                author_agent_id,
                author_display_name=author_display_name,
                surfaced_from_run_id=surfaced_from_run_id,
                channel=channel,
                tenant_id=tenant_id,
            ),
        )
    except Exception as e:
        logger.warning(
            "Failed to persist channel surface for %s from %s: %s",
            session_key,
            author_agent_id,
            e,
        )
        return None


async def clear_session_async(
    session_key: str,
    tenant_id: str = DEFAULT_TENANT,
) -> None:
    """Non-blocking wrapper around clear_session."""
    try:
        await _run_ordered_write(
            session_key,
            tenant_id,
            lambda: clear_session(session_key, tenant_id=tenant_id),
        )
    except Exception as e:
        logger.warning("Failed to clear chat session %s: %s", sanitize_log(session_key), e)


async def save_plan_state_async(
    session_key: str,
    plan_dict: dict[str, Any],
    tenant_id: str = DEFAULT_TENANT,
    *,
    strict: bool = False,
) -> None:
    """Persist asynchronously; strict callers require durability before proceeding."""
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(
            None,
            lambda: save_plan_state(session_key, plan_dict, tenant_id=tenant_id),
        )
    except Exception as e:
        if strict:
            raise
        logger.warning("Failed to persist plan state for %s: %s", sanitize_log(session_key), e)


async def clear_plan_state_async(
    session_key: str,
    tenant_id: str = DEFAULT_TENANT,
) -> None:
    """Non-blocking wrapper around clear_plan_state."""
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(
            None,
            lambda: clear_plan_state(session_key, tenant_id=tenant_id),
        )
    except Exception as e:
        logger.warning("Failed to clear plan state for %s: %s", sanitize_log(session_key), e)


async def update_model_override_async(
    session_key: str,
    model_id: str | None,
    tenant_id: str = DEFAULT_TENANT,
) -> None:
    """Non-blocking wrapper around update_model_override."""
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(
            None,
            lambda: update_model_override(session_key, model_id, tenant_id=tenant_id),
        )
    except Exception as e:
        logger.warning("Failed to persist model override for %s: %s", session_key, e)
