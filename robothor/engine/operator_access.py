"""Who may change how an agent behaves by asking for it in the chat.

One rule for every tool that does so: an owner or admin of the tenant whose
agents this engine runs, asking the main agent, in the run their own message
started, in a chat of their own. :func:`refusal` is ``None`` for that call and
one sentence for any other. :func:`actor` is who a change is recorded under,
and :func:`named` puts people's names into a history that keeps those ids.

The identity on a run is attribution, not authority: a sub-agent inherits the
person's, a resumed run restores it, a scheduled one can carry one. So the run
itself has to be theirs, started by their message and steered by nobody else.
So has the conversation: the model reads what everybody wrote in it, and does
not always tell whose words it follows. Nor is what the session remembers of
the person enough: their role is read again at each call, past the caches.

These functions read the database. Call them off the event loop.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

from robothor.db.connection import get_connection, tenant_scope

if TYPE_CHECKING:
    from robothor.engine.models import AgentRun
    from robothor.engine.tools.dispatch import ToolContext
    from robothor.identity import IdentityContext

logger = logging.getLogger(__name__)

__all__ = ["actor", "named", "refusal"]

_ADMINS = frozenset({"owner", "admin"})

#: The triggers of the chats an owner or admin can be recorded in. Not Slack or
#: a plugin channel: a sender there is never recorded as more than a member. Any
#: other is refused too, so a new one is admitted on purpose or not at all.
_CHATS = frozenset({"webchat", "telegram", "ide"})

#: What a Telegram run writes as its detail in a chat with one person: a turn,
#: or a step of a plan. A group's id is negative.
_DIRECT_CHAT = re.compile(r"(?:chat|plan|plan-exec|plan-revise):(\d+)(?:\|.*)?", re.DOTALL)

_ACCOUNT_NAMES = (
    "SELECT id::TEXT, COALESCE(NULLIF(display_name, ''), email::TEXT) "
    "FROM user_accounts WHERE id::TEXT = ANY(%s)"
)
_TELEGRAM_NAMES = (
    "SELECT user_id, display_name FROM tenant_users "
    "WHERE user_id = ANY(%s) AND tenant_id = %s AND display_name <> ''"
)

_NOT_MAIN = "Only the main agent can do this, when an owner or admin asks for it in the chat."
_NOT_CHAT = (
    "This works only while the main agent answers a message that an owner or admin "
    "sent in the dashboard's chat, on Telegram or in the IDE."
)
_SHARED = (
    "Other people can write in this conversation too, so this has to be asked for in a "
    "chat of your own with the main agent."
)
_STEERED = (
    "Somebody else may have written into this run while it was working, so this has to "
    "be asked for again in a new message."
)
_OTHER_TENANT = "The agents here belong to another tenant, so its own owner or admin has to ask."
_NOT_ADMIN = (
    "Only an owner or admin can ask for this, and the person in this chat is not "
    "recorded as one now."
)


def refusal(ctx: ToolContext) -> str | None:
    """Why this call may not change an agent, in one sentence, or ``None``."""
    from robothor.engine.deferrals import process_tenant_id
    from robothor.engine.session_registry import lookup

    if ctx.agent_id != "main":
        return _NOT_MAIN
    session = lookup(ctx.run_id)
    if session is None or not _answers_a_message(ctx, session.run):
        return _NOT_CHAT
    if not _in_their_own_chat(session.run):
        return _SHARED
    if session.steered_by_others:
        return _STEERED
    if ctx.tenant_id != process_tenant_id():
        return _OTHER_TENANT
    return None if _is_admin_now(ctx) else _NOT_ADMIN


def actor(ctx: ToolContext) -> str:
    """Who a change is recorded under: the person's account id, as on the page.

    Someone registered on Telegram without an account is their user id there.
    """
    person = _person(ctx) or ctx.identity
    if person is None:
        return ctx.user_id
    return person.user_account_id or person.tenant_user_id or ctx.user_id


def named(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``history`` with each ``actor`` id replaced by that person's name.

    An id nobody has any more stays as it is, and so does one whose name cannot
    be read. An account that is not here is looked for in the companies above:
    it may be somebody who switched in from there.
    """
    from robothor.auth.acting import homes_above
    from robothor.engine.deferrals import process_tenant_id

    here = process_tenant_id()
    ids = {row["actor"] for row in history if row["actor"]}
    names: dict[str, str] = {}
    try:
        if ids:
            everyone = f"{_ACCOUNT_NAMES} UNION ALL {_TELEGRAM_NAMES}"
            names = _read_names(everyone, list(ids), list(ids), here)
        for home in homes_above(here) if ids - names.keys() else ():
            with tenant_scope(home):
                names |= _read_names(_ACCOUNT_NAMES, list(ids - names.keys()))
    except Exception:
        logger.exception("Could not read who changed an agent; its history shows ids")
    return [{**row, "actor": names.get(row["actor"], row["actor"])} for row in history]


def _read_names(sql: str, *params: Any) -> dict[str, str]:
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(sql, params)
        return dict(cur.fetchall())


def _answers_a_message(ctx: ToolContext, run: AgentRun) -> bool:
    """Whether this run is the answer to a message a person sent in such a chat."""
    from robothor.engine.sandbox_policy import is_root_run

    return (
        ctx.person_driven
        and run.trigger_type in _CHATS
        and is_root_run(run)
        and not run.resume_from_run_id
        and not (ctx.is_benchmark or run.is_benchmark)
    )


def _in_their_own_chat(run: AgentRun) -> bool:
    """Whether only the person asking writes in the conversation this run answers.

    Not in a workspace or a group chat, nor in somebody else's conversation,
    which an owner may open by its key. One that cannot be told is not.
    """
    from robothor.engine.chat import derive_user_session_key, get_main_session_key
    from robothor.engine.config import _default_chat_id
    from robothor.engine.feature_flags import per_user_sessions_mode
    from robothor.engine.private_recall import _webchat_session_key
    from robothor.rooms.run_context import current_room_run

    if current_room_run() is not None:
        return False
    if run.trigger_type == "ide":
        return True  # it has only what was said on its own connection
    operators_chat = _default_chat_id()
    if run.trigger_type == "telegram":
        direct = _DIRECT_CHAT.fullmatch(run.trigger_detail or "")
        if direct is None or direct[1] != operators_chat:
            return direct is not None
    else:
        key = _webchat_session_key(run.trigger_detail)
        if key == derive_user_session_key("main", run.user_id):
            return True
        if key not in (get_main_session_key(), "agent:main:primary"):
            return False
    # The main conversation: the owner's in the dashboard and the operator's
    # Telegram chat at once, unless members of the dashboard share it.
    return per_user_sessions_mode() == "enforce" and not operators_chat.startswith("-")


def _person(ctx: ToolContext, *, fresh: bool = False) -> IdentityContext | None:
    """The person this run answers, as this tenant's records have them."""
    from robothor.identity import resolve_identity

    said = ctx.identity
    if said is None or not said.verified:
        return None
    return resolve_identity(said.channel, said.identifier, ctx.tenant_id, fresh=fresh)


def _is_admin_now(ctx: ToolContext) -> bool:
    person = _person(ctx, fresh=True)
    if person is None:
        return False
    return {ctx.user_role, person.role} <= _ADMINS and _account_agrees(ctx, person)


def _account_agrees(ctx: ToolContext, person: IdentityContext) -> bool:
    """Whether the person's dashboard account, if they have one, is an admin's.

    The Users page changes the account alone; Telegram keeps the role the person
    was registered with. Someone without an account in this tenant has only that.
    """
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT role, status FROM user_accounts "
                "WHERE tenant_id = %s AND (id = %s OR person_id = %s)",
                (ctx.tenant_id, person.user_account_id, person.person_id),
            )
            accounts = cur.fetchall()
    except Exception:
        logger.exception("Could not read the account of a person asking in the chat; refused")
        return False
    return not accounts or any(
        role in _ADMINS and status != "disabled" for role, status in accounts
    )
