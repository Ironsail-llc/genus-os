"""The dry run's own tools: a data source and a way to draft an email.

``sample_sales_figures`` stands in for a company's sales system. Each day's
figures are a pure function of the date, so a period always reports the same
numbers, and a run's provenance names a real tool call.

``sample_draft_email`` stands in for a company's outreach plugin: it proposes an
email from the review list the conversation is in, for a person to decide
there. It sends nothing.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

NAME = "sample_sales_figures"
DRAFT_NAME = "sample_draft_email"

SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": NAME,
        "description": (
            "Sample sales figures for a period (dry-run fixture data): revenue and "
            "orders per day. With no dates, the period the current run is for, "
            "else yesterday."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "start": {"type": "string", "description": "First day, YYYY-MM-DD"},
                "end": {"type": "string", "description": "Last day, YYYY-MM-DD"},
            },
            "required": [],
        },
    },
}


def figures_for(start: date, end: date) -> dict[str, Any]:
    """Revenue and orders for each day from ``start`` to ``end``, inclusive."""
    days = []
    day = start
    while day <= end and len(days) < 93:
        ordinal = day.toordinal()
        days.append(
            {
                "date": day.isoformat(),
                "revenue": 1000 + (ordinal % 17) * 25,
                "orders": 40 + ordinal % 7,
            }
        )
        day += timedelta(days=1)
    revenue = sum(d["revenue"] for d in days)
    orders = sum(d["orders"] for d in days)
    period = start.isoformat() if start == end else f"{start.isoformat()} to {end.isoformat()}"
    return {
        "period": period,
        "days": days,
        "revenue_total": revenue,
        "orders_total": orders,
        "note": f"Revenue {revenue:,} from {orders} orders ({period}).",
    }


def _period(args: dict[str, Any]) -> tuple[date, date]:
    try:
        start = date.fromisoformat(str(args["start"]))
        end = date.fromisoformat(str(args.get("end") or args["start"]))
        return start, end
    except (KeyError, ValueError):
        pass
    from robothor.rooms.run_context import current_room_run

    run = current_room_run()
    if run is not None and run.period_start and run.period_end:
        return run.period_start, run.period_end
    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    return yesterday, yesterday


async def handle(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    start, end = _period(args or {})
    return figures_for(start, end)


DRAFT_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": DRAFT_NAME,
        "description": (
            "Draft an email for the review list this conversation is in (dry-run fixture). "
            "Nothing is sent until a person approves it. Returns the operation_action_id."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "to": {"type": "string"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
            },
            "required": ["to", "subject", "body"],
        },
    },
}


def _draft(tenant_id: str, user_id: str, room_id: str, args: dict[str, Any]) -> dict[str, Any]:
    from uuid import uuid4

    from robothor.operations.store import Operations
    from robothor.rooms import outbound

    sender = outbound.sender_for(tenant_id, user_id)
    # The proposer (this run, its person, its workspace) is recorded by the store.
    action = Operations(tenant_id).propose(
        outbound.KIND,
        f"sample-draft:{uuid4()}",
        {
            "version": 1,
            "sender": sender.address,
            "reply_to": sender.reply_to,
            "recipient": [args["to"]],
            "cc": [],
            "subject": args["subject"],
            "body": args["body"],
            "on_behalf_of": {
                "user_id": sender.on_behalf_of.user_id,
                "display_name": sender.on_behalf_of.display_name,
            },
            "room_id": room_id,
        },
    )
    return {"operation_action_id": action}


async def draft_email(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    import asyncio

    from robothor.rooms.run_context import current_room_run

    run = current_room_run()
    if run is None or not run.room_id or not ctx.user_id:
        return {"error": "Ask for this in a review list."}
    return await asyncio.to_thread(_draft, ctx.tenant_id, ctx.user_id, run.room_id, args)


#: Added beside the built-in tools: the name, its schema, its handler.
SCHEMAS = {NAME: SCHEMA, DRAFT_NAME: DRAFT_SCHEMA}
HANDLERS = {NAME: handle, DRAFT_NAME: draft_email}
