"""Whether a tool call may act AS the person whose message it answers.

:func:`check` is asked before every call that uses something only the person may
use, such as an account they connected, and holds for that call alone.

One place admits it: the person's own private Assistant chat
(``docs/ASSISTANT.md``). Only the server makes its key and every other way of
writing into a conversation refuses it, so what the model reads there as the
person's words is theirs. That is not so of any other conversation, where an
owner, a service or another channel can write.

The identity on a run is attribution, not authority: a sub-agent inherits the
person's, a resumed run restores it, a scheduled one can carry one. So the run
itself has to be the answer to their message.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from robothor.assistant.keys import ASSISTANT_AGENT
from robothor.assistant.store import owner_of_session_key
from robothor.auth.accounts import get_account_by_id
from robothor.db.connection import tenant_scope
from robothor.engine.operator_access import _answers_a_message
from robothor.engine.private_recall import _webchat_session_key
from robothor.engine.session_registry import lookup
from robothor.rooms.run_context import current_room_run

if TYPE_CHECKING:
    from robothor.engine.tools.dispatch import ToolContext

logger = logging.getLogger(__name__)

__all__ = ["Verdict", "check"]


@dataclass(frozen=True)
class Verdict:
    """Whose account a call may use, or why it may use nobody's."""

    #: ``user_accounts.id`` in the run's tenant. Empty when refused.
    account_id: str = ""
    refusal: str | None = None


_OTHER_AGENT = Verdict(
    refusal="Your connected account can be used by only the Assistant, so ask it in your own "
    "private Assistant chat."
)
_NOT_THEIR_MESSAGE = Verdict(
    refusal="Your connected account is used only to answer a message you sent yourself, so ask "
    "in your own private Assistant chat."
)
_NOT_THEIR_CHAT = Verdict(
    refusal="Your connected account is used only in your own private Assistant chat, so ask there."
)
_STEERED = Verdict(
    refusal="Somebody else may have written into this run while it was working, so ask again in "
    "a new message."
)
_INACTIVE = Verdict(
    refusal="Your account here is not active, so ask an administrator to activate it."
)
_UNREADABLE = Verdict(
    refusal="Your account could not be checked just now, so try again in a moment."
)


def check(ctx: ToolContext) -> Verdict:
    """Whether this call may act as the person, and as which account.

    Reads the database at each call, past every cache: call it off the event
    loop. What cannot be read is refused.
    """
    if ctx.agent_id != ASSISTANT_AGENT:
        return _OTHER_AGENT
    session = lookup(ctx.run_id)
    if session is None or current_room_run() or not _answers_a_message(ctx, session.run):
        return _NOT_THEIR_MESSAGE
    run, person = session.run, session.identity
    if (
        run.trigger_type != "webchat"
        or person is None
        or not person.verified
        or person.acting
        or (person.channel, person.identifier) != ("webchat", run.user_id)
        or not ctx.tenant_id == run.tenant_id == person.tenant_id
    ):
        return _NOT_THEIR_CHAT
    if session.steered_by_others:
        return _STEERED
    try:
        if owner_of_session_key(_webchat_session_key(run.trigger_detail), run.tenant_id) != (
            run.user_id
        ):
            return _NOT_THEIR_CHAT
        with tenant_scope(run.tenant_id):
            account = get_account_by_id(run.user_id)
    except Exception as error:  # noqa: BLE001 - its text may quote the chat's key
        logger.error(
            "Could not check whose private chat a tool call is in: %s", type(error).__name__
        )
        return _UNREADABLE
    if not account or (account["tenant_id"], account["status"]) != (run.tenant_id, "active"):
        return _INACTIVE
    return Verdict(account_id=run.user_id)
