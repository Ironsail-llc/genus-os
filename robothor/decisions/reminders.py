"""Reminders before a decision is due, and the optional daily summary.

:func:`sweep` runs every minute from the engine's watchdog, for the engine's own
tenant. A notice is a row in the person's own notifications (the Inbox shows
them), and the fact that it was sent is a ``decision_notices`` row written in
the same transaction. So a restart, a second engine or a repeated sweep sends
nothing twice, and a sweep that fails half way sends nothing at all and is
tried again a minute later.

**When.** An item has a window, from when it was created to when it is due. Its
owner is reminded when half the window is left, at most 24 hours before; the
backup when a quarter is left, at most 4 hours before. Nothing is sent once the
due time has passed, nor for a window under 30 minutes: whoever asked with so
little time is already asking on a channel. Changing the due date starts again.

**How many.** One note per person per sweep, however many items it covers.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from robothor.crm.dal import send_notification
from robothor.db.connection import tenant_scope
from robothor.decisions.store import Decisions, item_link
from robothor.rooms.access import Actor
from robothor.rooms.approvals import MEMBER_ROLES, list_member_actions

logger = logging.getLogger(__name__)

__all__ = ["sweep"]

_WINDOW = "(x.due_at - x.created_at)"
_OWNER_AT = f"x.due_at - LEAST(interval '24 hours', {_WINDOW} / 2)"
_BACKUP_AT = f"x.due_at - LEAST(interval '4 hours', {_WINDOW} / 4)"
_LISTED = 5
_KEEP_DAYS = 90


def sweep(tenant_id: str, *, now: datetime | None = None) -> dict[str, int]:
    """Send what is due now. ``now`` is only for the daily summary's clock."""
    with tenant_scope(tenant_id):
        decisions = Decisions(tenant_id)
        return {
            "reminders": _remind(decisions),
            "summaries": _summarize(decisions, now or datetime.now(UTC)),
        }


def _claim(cur: Any, tenant: str, user: str, key: str) -> bool:
    """Whether this notice is ours to send: true once per person and key."""
    cur.execute(
        "INSERT INTO decision_notices (tenant_id, user_id, notice_key) VALUES (%s, %s, %s) "
        "ON CONFLICT DO NOTHING",
        (tenant, user, key),
    )
    return bool(cur.rowcount == 1)


def _accounts(cur: Any, tenant: str) -> list[dict[str, Any]]:
    cur.execute(
        "SELECT id::text AS id, role FROM user_accounts WHERE tenant_id = %s AND status = 'active'",
        (tenant,),
    )
    return [dict(r) for r in cur.fetchall()]


def _with_role(accounts: list[dict[str, Any]], role: str) -> list[str]:
    """The people a role stands for. With no administrator it is the owner."""
    found = [a["id"] for a in accounts if a["role"] == role]
    if not found and role == "admin":
        found = [a["id"] for a in accounts if a["role"] == "owner"]
    return found


def _still_theirs(tenant: str, row: dict[str, Any], cache: dict[str, set[str]]) -> bool:
    """A member owns only what the member rule lets them decide right now."""
    if row["owner_account_role"] not in MEMBER_ROLES:
        return True
    user = row["owner_user_id"]
    if user not in cache:
        me = Actor(user_id=user, role=row["owner_account_role"], tenant_id=tenant)
        cache[user] = {a["id"] for a in list_member_actions(me)}
    return row["id"] in cache[user]


def _remind(decisions: Decisions) -> int:
    tenant = decisions.tenant
    with decisions.ops.transaction() as cur:
        cur.execute(
            f"{decisions._listed('open')} SELECT x.kind, x.id, x.due_at, x.owner_user_id, "
            "x.owner_role, x.owner_account_role, x.backup_user_id, x.backup_role, "
            f"{_BACKUP_AT} <= now() AS backup_due FROM x "
            f"WHERE x.due_at > now() AND {_WINDOW} >= interval '30 minutes' "
            f"AND {_OWNER_AT} <= now() ORDER BY x.due_at, x.kind, x.id",
            decisions._params(),
        )
        due = [dict(r) for r in cur.fetchall()]
        if not due:
            return 0
        accounts = _accounts(cur, tenant)
        member_items: dict[str, set[str]] = {}
        notes: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in due:
            if row["owner_user_id"] and _still_theirs(tenant, row, member_items):
                owners = [row["owner_user_id"]]
            else:
                owners = _with_role(accounts, row["owner_role"] or "admin")
            stages = [("owner", owners)]
            if row["backup_due"]:
                backups = (
                    [row["backup_user_id"]]
                    if row["backup_user_id"]
                    else _with_role(accounts, row["backup_role"])
                )
                stages.append(("backup", [b for b in backups if b not in owners]))
            for stage, users in stages:
                key = f"{stage}:{row['kind']}:{row['id']}:{int(row['due_at'].timestamp())}"
                for user in users:
                    if _claim(cur, tenant, user, key):
                        notes[(user, stage)].append(row)
        for (user, stage), rows in notes.items():
            _send_reminder(decisions, cur, user, stage, rows)
        if notes:
            cur.execute(
                "DELETE FROM decision_notices WHERE tenant_id = %s "
                "AND created_at < now() - %s * interval '1 day'",
                (tenant, _KEEP_DAYS),
            )
        return len(notes)


def _lines(rows: list[dict[str, Any]], total: int) -> str:
    lines = [f"- {r['title'][:160]}" for r in rows]
    if total > len(rows):
        lines.append(f"- and {total - len(rows)} more")
    return "\n".join(lines)


def _send_reminder(
    decisions: Decisions, cur: Any, user: str, stage: str, rows: list[dict[str, Any]]
) -> None:
    shown = [r for r in (decisions.get(d["kind"], d["id"], cur=cur) for d in rows[:_LISTED]) if r]
    count = len(rows)
    noun = "1 decision is" if count == 1 else f"{count} decisions are"
    subject = f"{noun} due soon"
    if stage == "backup":
        subject += ", and you are the backup"
    send_notification(
        from_agent="system",
        to_agent=user,
        notification_type="info",
        subject=subject,
        body=_lines(shown, count),
        metadata={
            "event": "decision_reminder",
            "stage": stage,
            "link": item_link(rows[0]["kind"], rows[0]["id"]) if count == 1 else "/?v=inbox",
            "decisions": [f"{r['kind']}:{r['id']}" for r in rows[:50]],
        },
        tenant_id=decisions.tenant,
        cur=cur,
    )


def _summarize(decisions: Decisions, now: datetime) -> int:
    tenant = decisions.tenant
    sent = 0
    with decisions.ops.transaction() as cur:
        cur.execute(
            "SELECT s.user_id::text AS id, s.summary_hour, s.timezone, u.role "
            "FROM decision_settings s JOIN user_accounts u "
            "ON u.tenant_id = s.tenant_id AND u.id = s.user_id AND u.status = 'active' "
            "WHERE s.tenant_id = %s AND s.daily_summary",
            (tenant,),
        )
        for person in [dict(r) for r in cur.fetchall()]:
            local = now.astimezone(ZoneInfo(person["timezone"]))
            if local.hour < person["summary_hour"]:
                continue
            if _claim(cur, tenant, person["id"], f"summary:{local.date().isoformat()}"):
                sent += _send_summary(decisions, cur, person)
    return sent


def _send_summary(decisions: Decisions, cur: Any, person: dict[str, Any]) -> int:
    """One short note, or nothing on a day when nothing waits."""
    if person["role"] in MEMBER_ROLES:
        me = Actor(user_id=person["id"], role=person["role"], tenant_id=decisions.tenant)
        own = [decisions.get("action", a["id"], cur=cur) for a in list_member_actions(me)]
        mine = [r for r in own if r]
        total, free = len(mine), 0
    elif person["role"] in ("owner", "admin"):
        page = decisions.page(owner="mine", user_id=person["id"], limit=_LISTED, cur=cur)
        mine, total = page["rows"], page["total"]
        free = decisions.counts(user_id=person["id"], cur=cur)["unassigned"]
    else:
        return 0
    if not total and not free:
        return 0
    parts = [f"{total} waiting on you"] if total else []
    if free:
        parts.append(f"{free} with no owner")
    send_notification(
        from_agent="system",
        to_agent=person["id"],
        notification_type="info",
        subject=f"Today in your Inbox: {', '.join(parts)}",
        body=_lines(mine[:_LISTED], total),
        metadata={
            "event": "decision_summary",
            "link": "/?v=inbox",
            "decisions": [f"{r['kind']}:{r['id']}" for r in mine[:_LISTED]],
        },
        tenant_id=decisions.tenant,
        cur=cur,
    )
    return 1
