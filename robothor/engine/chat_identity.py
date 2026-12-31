"""Resolve webchat senders and identify the corresponding direct session."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from robothor.identity import IdentityContext


def _resolve_webchat_identity(auth: Any) -> IdentityContext | None:
    """Resolve the webchat account once. Service calls have no human reader."""
    if getattr(auth, "is_service", False):
        return None

    from robothor.identity import resolve_identity

    return resolve_identity("webchat", auth.user_id, auth.tenant_id)


def derive_user_session_key(agent_id: str, user_id: str) -> str:
    """The session key one member's conversation with ``agent_id`` lives under.

    The ONE place this shape is written. Two callers need it — the request path
    in chat.py and :class:`~robothor.engine.channels.webchat.WebchatChannel`, which
    has to write a delivery into the same session the member's own requests land
    in. Derived twice, they would drift the first time either changed and a
    briefing would land in a session nobody reads.
    """
    return f"agent:{agent_id or 'main'}:user:{user_id}"
