"""Validate Telegram plan ownership and content before background execution."""

from __future__ import annotations

import asyncio
from typing import Any

from robothor.engine.plan_integrity import plan_hash
from robothor.identity.resolvers import access_ended


def approval_error(bot: Any, callback: Any, plan: Any) -> str | None:
    if plan.status != "pending":
        return "Plan is already being executed"
    if plan.plan_hash and plan.plan_hash != plan_hash(plan.plan_text):
        return "Plan changed; request a new revision"
    creator = plan.creator_sender_info or {}
    sender_id = str(callback.from_user.id) if callback.from_user else ""
    author_id = str(creator.get("telegram_user_id", ""))
    if sender_id != author_id and not bot._sender_is_owner(sender_id):
        return "Only the plan author or instance owner can approve"
    return None


async def admission_error(bot: Any, callback: Any, session: Any) -> str | None:
    """Why the waiting plan may not run, or None; the caller then marks it approved.

    An approved plan runs as its author, whoever pressed the button, so their
    access is read too. The one who pressed it was checked on the way in.
    """
    plan = session.active_plan
    if error := approval_error(bot, callback, plan):
        return error
    author_id = str((getattr(plan, "creator_sender_info", None) or {}).get("telegram_user_id", ""))
    if not author_id or (callback.from_user and str(callback.from_user.id) == author_id):
        return None
    ended = await asyncio.to_thread(access_ended, "telegram", author_id, bot.config.tenant_id)
    if ended == "unread":
        return "The plan author's account can't be checked right now. Try again."
    if ended:
        return "The plan author's access is turned off"
    # Another press, or a new plan, may have come in meanwhile.
    if session.active_plan is not plan:
        return "Plan no longer active"
    return approval_error(bot, callback, plan)
