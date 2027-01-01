"""Validate Telegram plan ownership and content before background execution."""

from __future__ import annotations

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
    if sender_id != author_id:
        if not bot._sender_is_owner(sender_id):
            return "Only the plan author or instance owner can approve"
        # The plan runs as its author; the sender was checked on the way in.
        if author_id and access_ended("telegram", author_id, bot.config.tenant_id):
            return "The plan author's account is disabled"
    return None
