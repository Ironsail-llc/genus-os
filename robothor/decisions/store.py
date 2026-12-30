"""One tenant's decisions: the list, whose each one is, and what may change.

Every read is one SQL statement over the four source tables, so totals are the
real totals and a page is a page. Every connection carries the tenant's
row-level security (``Operations.transaction``) as well as a ``tenant_id``
filter.

**Default owner.** The person it is for, when that person can decide it: the
one a proposal was made for, the one whose run asked, or a task's assignee.
Otherwise the tenant's administrators (role ``admin``). **Default backup:** the
administrators, or the tenant's owner when the administrators already own it.
**Default due date:** when it expires; for a task, its due date, else its
deadline, else three days after it was created. ``decision_owners`` holds only
what somebody changed.

Naming an owner grants nothing. Who may decide is still each kind's own rule,
and only somebody that rule admits can be named.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from robothor.crm.dal import send_notification
from robothor.decisions import rules
from robothor.operations.practice import ENVELOPE_SQL, PRACTICE_SQL
from robothor.operations.store import Conflict, Operations
from robothor.rooms.approvals import MEMBER_DECIDABLE_KINDS

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = [
    "ASSIGNABLE_ROLES",
    "KINDS",
    "MAX_GROUP",
    "MAX_PAGE",
    "STATES",
    "Decisions",
    "NotFound",
    "Refused",
    "item_link",
]

KINDS = ("action", "question", "workflow", "task")
STATES = ("open", "expired", "practice")
ASSIGNABLE_ROLES = frozenset({"owner", "admin"})
MAX_PAGE = 200
#: The most items one group review previews or decides.
MAX_GROUP = 100
#: How far back the Expired list goes. Nothing is deleted: a link to an older
#: item still opens it.
EXPIRED_DAYS = 90

_KEEP: Any = object()


class NotFound(LookupError):  # noqa: N818
    """Not a decision of this tenant."""


class Refused(ValueError):  # noqa: N818
    """The request makes no sense for this item; the message says why, plainly."""


def item_link(kind: str, item_id: str) -> str:
    """The one link that opens a decision."""
    return f"/?v=inbox&item={kind}:{item_id}"


# ─── the four sources, as one shape ──────────────────────────────────────

_INNER = (
    f"CASE WHEN {ENVELOPE_SQL} AND jsonb_typeof(a.payload->'payload') = 'object' "
    "THEN a.payload->'payload' ELSE a.payload END"
)

#: A proposal made in a review list belongs to that list, which shows its own
#: one line here (``SUMMARY_SOURCES`` in the bridge router). So does one made
#: elsewhere while it is what an item of a live list waits on.
_IN_REVIEW_LIST = (
    "(EXISTS (SELECT 1 FROM rooms r WHERE r.tenant_id = a.tenant_id AND r.id = a.room_id "
    "AND r.kind = 'review') OR EXISTS (SELECT 1 FROM room_review_items i JOIN rooms r "
    "ON r.tenant_id = i.tenant_id AND r.id = i.room_id WHERE i.tenant_id = a.tenant_id "
    "AND i.operation_action_id = a.id AND i.needs_decision AND r.archived_at IS NULL))"
)

_WHERE: dict[str, dict[str, str]] = {
    "action": {
        "open": f"a.status = 'review' AND a.expires_at > now() AND NOT {PRACTICE_SQL} "
        f"AND NOT {_IN_REVIEW_LIST}",
        "expired": f"a.status = 'review' AND a.expires_at <= now() AND NOT {PRACTICE_SQL} "
        f"AND NOT {_IN_REVIEW_LIST}",
        "practice": PRACTICE_SQL,
    },
    "question": {
        "open": "q.status = 'pending' AND q.expires_at > now()",
        "expired": "(q.status = 'expired' OR (q.status = 'pending' AND q.expires_at <= now()))",
        "practice": "false",
    },
    "workflow": {
        "open": "w.status = 'pending' AND w.expires_at > now()",
        "expired": "(w.status = 'expired' OR (w.status = 'pending' AND w.expires_at <= now()))",
        "practice": "false",
    },
    "task": {
        # A dismissed suggestion is resolved with its status left as it was. Not
        # every resolved task: one that was reopened keeps its old resolved_at.
        "open": "t.requires_human IS TRUE AND t.deleted_at IS NULL "
        "AND NOT (t.resolved_at IS NOT NULL AND COALESCE(t.resolution, '') = 'dismissed') "
        "AND COALESCE(t.status, '') NOT IN ('DONE', 'CANCELED') "
        "AND (t.follow_up_at IS NULL OR t.follow_up_at <= now())",
        "expired": "false",
        "practice": "false",
    },
}


def _state(kind: str) -> str:
    where = _WHERE[kind]
    return (
        f"CASE WHEN {where['practice']} THEN 'practice' WHEN {where['open']} THEN 'open' "
        f"WHEN {where['expired']} THEN 'expired' ELSE 'done' END"
    )


_SOURCE = {
    "action": f"""
SELECT 'action' AS kind, a.id::text AS id, {_state("action")} AS state,
       'action:' || COALESCE(CASE WHEN {ENVELOPE_SQL} THEN NULLIF(btrim(a.payload->>'kind'), '')
                             END, a.kind) AS group_key,
       concat_ws(' ', a.kind, {_INNER}->>'summary', {_INNER}->>'title', {_INNER}->>'subject',
                 {_INNER}->>'recipient', a.payload->>'rationale') AS search,
       a.proposed_for_user_id AS for_user, a.kind = ANY(%(member_kinds)s) AS member_ok,
       a.groupable AND a.kind <> ALL(%(sends)s) AS groupable,
       a.renewable OR a.kind = ANY(%(renewable)s) AS renewable,
       a.created_at, a.expires_at, a.expires_at AS natural_due
FROM operation_actions a WHERE a.tenant_id = %(tenant)s""",
    "question": f"""
SELECT 'question', q.id::text, {_state("question")}, 'question:' || q.agent_id,
       concat_ws(' ', q.agent_id, q.question),
       CASE WHEN ar.user_id ~* '^[0-9a-f]{{8}}(-[0-9a-f]{{4}}){{3}}-[0-9a-f]{{12}}$'
            THEN ar.user_id::uuid END,
       false, false, false, q.created_at, q.expires_at, q.expires_at
FROM agent_questions q
LEFT JOIN agent_runs ar ON ar.tenant_id = q.tenant_id AND ar.id = q.run_id
WHERE q.tenant_id = %(tenant)s""",
    "workflow": f"""
SELECT 'workflow', w.id::text, {_state("workflow")}, 'workflow:' || w.workflow_id,
       concat_ws(' ', w.workflow_id, w.prompt), NULL::uuid,
       false, false, false, w.created_at, w.expires_at, w.expires_at
FROM workflow_approvals w WHERE w.tenant_id = %(tenant)s""",
    "task": f"""
SELECT 'task', t.id::text, {_state("task")}, 'task',
       concat_ws(' ', t.title, t.question_for_operator), t.assignee_id,
       false, false, false, t.created_at, NULL::timestamptz,
       COALESCE(t.due_at, t.sla_deadline_at, t.created_at + interval '3 days')
FROM crm_tasks t WHERE t.tenant_id = %(tenant)s""",
}
_ID_COLUMN = {"action": "a.id", "question": "q.id", "workflow": "w.id", "task": "t.id"}

#: ``d`` with its owner, backup and due date. ``u`` and ``b`` join only an
#: active account that may decide the item.
_CAN_DECIDE = "({x}.role IN ('owner', 'admin') OR (d.member_ok AND {x}.role IN ('member', 'user')))"
_OWNED = f"""
SELECT d.*, o.dismissed_at, o.renewed_as, COALESCE(o.rev, 0) AS rev,
       COALESCE(LEAST(o.due_at, d.expires_at), d.natural_due) AS due_at,
       u.id::text AS owner_user_id, u.display_name AS owner_name, u.role AS owner_account_role,
       CASE WHEN u.id IS NULL THEN COALESCE(o.owner_role, 'admin') END AS owner_role,
       b.id::text AS backup_user_id, b.display_name AS backup_name,
       CASE WHEN b.id IS NOT NULL THEN NULL
            WHEN o.backup_role IS NOT NULL THEN o.backup_role
            WHEN u.id IS NULL AND COALESCE(o.owner_role, 'admin') = 'admin' THEN 'owner'
            ELSE 'admin' END AS backup_role
FROM d
LEFT JOIN decision_owners o ON o.tenant_id = %(tenant)s AND o.kind = d.kind AND o.item_id = d.id
LEFT JOIN user_accounts u ON u.tenant_id = %(tenant)s AND u.status = 'active'
     AND u.id = COALESCE(o.owner_user_id, CASE WHEN o.owner_role IS NULL THEN d.for_user END)
     AND {_CAN_DECIDE.format(x="u")}
LEFT JOIN user_accounts b ON b.tenant_id = %(tenant)s AND b.status = 'active'
     AND b.id = o.backup_user_id AND {_CAN_DECIDE.format(x="b")}"""

_COLUMNS = {
    "action": "SELECT id::text AS id, kind, payload, created_at, expires_at, status, decided_by, "
    "room_id::text AS room_id FROM operation_actions",
    "question": "SELECT id::text AS id, run_id::text AS run_id, agent_id, question, options, "
    "status, answered_by AS decided_by, created_at, expires_at FROM agent_questions",
    "workflow": "SELECT id::text AS id, run_id::text AS run_id, workflow_id, prompt, detail, "
    "status, decided_by, created_at, expires_at FROM workflow_approvals",
    "task": "SELECT id::text AS id, title, body, status, question_for_operator, "
    "assigned_to_agent, created_at FROM crm_tasks",
}


def _is_uuid(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


class Decisions:
    """One tenant's waiting decisions."""

    def __init__(self, tenant_id: str):
        self.ops = Operations(tenant_id)
        self.tenant = self.ops.tenant

    # ─── reading ─────────────────────────────────────────────────────────

    def _params(self, **extra: Any) -> dict[str, Any]:
        return {
            "tenant": self.tenant,
            "member_kinds": sorted(MEMBER_DECIDABLE_KINDS),
            "sends": sorted(rules.NEVER_GROUPABLE),
            "renewable": sorted(rules.RENEWABLE_KINDS),
            **extra,
        }

    def _listed(self, state: str) -> str:
        """``WITH d, x``: ``x`` is every item in ``state`` with its owner."""
        parts = [
            f"{_SOURCE[kind]} AND {_WHERE[kind][state]}"
            for kind in KINDS
            if _WHERE[kind][state] != "false"
        ]
        put_away = (
            "WHERE o.dismissed_at IS NULL AND o.renewed_as IS NULL "
            f"AND d.expires_at > now() - interval '{EXPIRED_DAYS} days'"
        )
        return (
            f"WITH d AS ({' UNION ALL '.join(parts)}), "
            f"x AS ({_OWNED} {put_away if state == 'expired' else ''}) "
        )

    @staticmethod
    def _filters(owner: str, group: str | None, q: str) -> str:
        out = ["true"]
        if owner == "mine":
            out.append("%(me)s IN (x.owner_user_id, x.backup_user_id)")
        elif owner == "unassigned":
            out.append("x.owner_user_id IS NULL")
        if group:
            out.append("x.group_key = %(group)s")
        if q:
            out.append("strpos(lower(x.search), lower(%(q)s)) > 0")
        return " AND ".join(out)

    def page(
        self,
        *,
        state: str = "open",
        owner: str = "all",
        user_id: str | None = None,
        group: str | None = None,
        q: str = "",
        limit: int = 50,
        offset: int = 0,
        cur: Any = None,
    ) -> dict[str, Any]:
        """``{rows, total, groups}``. ``groups`` counts every match, whatever
        page is shown and whichever group is chosen. Open items come group by
        group, the group with the nearest deadline first."""
        if state not in STATES:
            raise Refused(f"state must be one of {', '.join(STATES)}")
        if owner not in ("all", "mine", "unassigned"):
            raise Refused("owner must be all, mine or unassigned")
        if cur is None:
            with self.ops.transaction() as cursor:
                return self.page(
                    state=state,
                    owner=owner,
                    user_id=user_id,
                    group=group,
                    q=q,
                    limit=limit,
                    offset=offset,
                    cur=cursor,
                )
        q = q.strip()
        params = self._params(
            me=user_id or "",
            group=group,
            q=q,
            limit=min(max(int(limit), 1), MAX_PAGE),
            offset=max(int(offset), 0),
        )
        listed = self._listed(state)
        cur.execute(
            f"{listed} SELECT group_key, count(*)::int AS count, bool_and(groupable) AS groupable, "
            f"min(due_at) AS due_at FROM x WHERE {self._filters(owner, None, q)} "
            "GROUP BY group_key ORDER BY min(due_at) NULLS LAST, group_key",
            params,
        )
        groups = [
            {
                "key": g["group_key"],
                "label": rules.group_label(g["group_key"]),
                "count": g["count"],
                "groupable": bool(g["groupable"]) and state == "open",
            }
            for g in cur.fetchall()
        ]
        order = {
            "open": "min(due_at) OVER (PARTITION BY group_key) NULLS LAST, group_key, "
            "due_at NULLS LAST, created_at, kind, id",
            "expired": "expires_at DESC, kind, id",
            "practice": "created_at DESC, kind, id",
        }[state]
        cur.execute(
            f"{listed} SELECT * FROM x WHERE {self._filters(owner, group, q)} "
            f"ORDER BY {order} LIMIT %(limit)s OFFSET %(offset)s",
            params,
        )
        rows = self._with_source(cur, [dict(r) for r in cur.fetchall()])
        total = sum(g["count"] for g in groups if not group or g["key"] == group)
        return {"rows": rows, "total": total, "groups": groups}

    def counts(self, *, user_id: str | None = None, cur: Any = None) -> dict[str, int]:
        """The figures beside the filters: open, mine, unassigned, overdue,
        expired, practice."""
        if cur is None:
            with self.ops.transaction() as cursor:
                return self.counts(user_id=user_id, cur=cursor)
        params = self._params(me=user_id or "")
        cur.execute(
            f"{self._listed('open')} SELECT count(*)::int AS open, "
            f"count(*) FILTER (WHERE {self._filters('mine', None, '')})::int AS mine, "
            f"count(*) FILTER (WHERE {self._filters('unassigned', None, '')})::int AS unassigned, "
            "count(*) FILTER (WHERE x.due_at <= now())::int AS overdue FROM x",
            params,
        )
        out = dict(cur.fetchone())
        for state in ("expired", "practice"):
            cur.execute(f"{self._listed(state)} SELECT count(*)::int AS n FROM x", params)
            out[state] = cur.fetchone()["n"]
        return out

    def open_by_kind(self) -> dict[str, int]:
        """How many of each kind wait, for the badge."""
        with self.ops.transaction() as cur:
            cur.execute(
                f"{self._listed('open')} SELECT kind, count(*)::int AS n FROM x GROUP BY kind",
                self._params(),
            )
            return {r["kind"]: r["n"] for r in cur.fetchall()}

    def get(self, kind: str, item_id: str, *, cur: Any = None) -> dict[str, Any] | None:
        """One item in whatever state it is in, or None when it is not this tenant's."""
        if cur is None:
            with self.ops.transaction() as cursor:
                return self.get(kind, item_id, cur=cursor)
        if kind not in KINDS or not _is_uuid(item_id):
            return None
        cur.execute(
            f"WITH d AS ({' UNION ALL '.join(_SOURCE[k] + (' AND ' + _ID_COLUMN[k] + ' = %(id)s::uuid' if k == kind else ' AND false') for k in KINDS)}), "
            f"x AS ({_OWNED}) SELECT * FROM x",
            self._params(id=str(item_id)),
        )
        found = cur.fetchone()
        return self._with_source(cur, [dict(found)])[0] if found else None

    def _with_source(self, cur: Any, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Add each item's own row as ``source``, its title and its reason."""
        by_kind: dict[str, dict[str, Any]] = {}
        for kind in {r["kind"] for r in rows}:
            cur.execute(
                f"{_COLUMNS[kind]} WHERE tenant_id = %s AND id = ANY(%s::uuid[])",
                (self.tenant, [r["id"] for r in rows if r["kind"] == kind]),
            )
            by_kind[kind] = {s["id"]: dict(s) for s in cur.fetchall()}
        out = []
        for row in rows:
            source = by_kind[row["kind"]].get(row["id"])
            if source is None:  # removed between the two reads
                continue
            row.pop("search", None)
            row["source"] = source
            row["title"] = _title(row["kind"], source)
            row["group_label"] = rules.group_label(row["group_key"])
            row["reason"] = None
            if row["state"] == "expired":
                row["reason"] = rules.expired_reason(row["kind"])
            elif row["state"] == "done":
                # Undecided, neither open nor expired: it belongs to a review list.
                elsewhere = row["kind"] == "action" and source["status"] == "review"
                row["reason"] = (
                    rules.IN_REVIEW_LIST if elsewhere else rules.done_reason(source["status"])
                )
            out.append(row)
        return out

    def people(self) -> list[dict[str, str]]:
        """Who can be named as an owner of any decision: active owners and admins."""
        with self.ops.transaction() as cur:
            cur.execute(
                "SELECT id::text AS id, display_name AS name, role FROM user_accounts "
                "WHERE tenant_id = %s AND status = 'active' AND role IN ('owner', 'admin') "
                "ORDER BY lower(display_name), id",
                (self.tenant,),
            )
            return [dict(r) for r in cur.fetchall()]

    # ─── changing whose it is ────────────────────────────────────────────

    def _lock(self, cur: Any, kind: str, item_id: str) -> dict[str, Any]:
        """The item, with every change to its ``decision_owners`` row held off."""
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"decision:{self.tenant}:{kind}:{item_id}",),
        )
        row = self.get(kind, item_id, cur=cur)
        if row is None:
            raise NotFound("There is no such item here.")
        return row

    def _person_or_role(
        self, cur: Any, row: dict[str, Any], value: Any
    ) -> tuple[str | None, str | None]:
        """``(user_id, role)`` for a named owner; ``(None, None)`` is the default."""
        if not value:
            return None, None
        user, role = value.get("user_id"), value.get("role")
        if bool(user) == bool(role):
            raise Refused("Name a person or a role.")
        if role:
            if role not in ASSIGNABLE_ROLES:
                raise Refused("Only owners and administrators can decide this.")
            return None, str(role)
        allowed = ["owner", "admin"]
        if row["member_ok"] and str(row["for_user"] or "") == str(user):
            allowed += ["member", "user"]
        found = None
        if _is_uuid(user):
            cur.execute(
                "SELECT id::text AS id FROM user_accounts WHERE tenant_id = %s AND id = %s "
                "AND status = 'active' AND role = ANY(%s)",
                (self.tenant, str(user), allowed),
            )
            found = cur.fetchone()
        if found is None:
            raise Refused("That person cannot decide this. Choose an owner or administrator.")
        return found["id"], None

    def assign(
        self,
        kind: str,
        item_id: str,
        actor: str,
        *,
        owner: Any = _KEEP,
        backup: Any = _KEEP,
        due_at: Any = _KEEP,
        expected_rev: int | None = None,
    ) -> dict[str, Any]:
        """Change an open item's owner, backup or due date. What is not given
        is kept; None goes back to the default. ``expected_rev`` refuses a
        change made from an out-of-date view (``Conflict``)."""
        with self.ops.transaction() as cur:
            row = self._lock(cur, kind, item_id)
            if row["state"] != "open":
                raise Conflict("This item is no longer waiting.")
            if expected_rev is not None and expected_rev != row["rev"]:
                raise Conflict("Someone else changed this. Look again before you change it.")
            sets: dict[str, Any] = {}
            if owner is not _KEEP:
                sets["owner_user_id"], sets["owner_role"] = self._person_or_role(cur, row, owner)
            if backup is not _KEEP:
                sets["backup_user_id"], sets["backup_role"] = self._person_or_role(cur, row, backup)
            if due_at is not _KEEP:
                sets["due_at"] = self._due(row, due_at)
            if not sets:
                return row
            sets["assigned_by"] = actor
            self._write(cur, kind, item_id, sets)
            self.ops.audit(
                cur,
                item_id,
                "decision.assigned",
                actor,
                {
                    "kind": kind,
                    **{k: str(v) if v else None for k, v in sets.items() if k != "assigned_by"},
                },
            )
            fresh = self.get(kind, item_id, cur=cur)
            assert fresh is not None  # noqa: S101 - read under the lock above
            told = sets.get("owner_user_id")
            if told and told != row["owner_user_id"] and told != actor.partition(":")[2]:
                send_notification(
                    from_agent="system",
                    to_agent=told,
                    notification_type="info",
                    subject=f"You now own a decision: {fresh['title'][:160]}",
                    metadata={
                        "event": "decision_assigned",
                        "link": item_link(kind, item_id),
                        "decisions": [f"{kind}:{item_id}"],
                    },
                    tenant_id=self.tenant,
                    cur=cur,
                )
            return fresh

    @staticmethod
    def _due(row: dict[str, Any], due_at: datetime | None) -> datetime | None:
        if due_at is None:
            return None
        if due_at.tzinfo is None:
            due_at = due_at.replace(tzinfo=UTC)
        if due_at <= datetime.now(UTC):
            raise Refused("Choose a due date in the future.")
        if row["expires_at"] is not None and due_at > row["expires_at"]:
            raise Refused("This expires before that date. Choose an earlier due date.")
        return due_at

    def _write(self, cur: Any, kind: str, item_id: str, sets: dict[str, Any]) -> None:
        names = list(sets)  # fixed column names from this module, never input
        cur.execute(
            f"INSERT INTO decision_owners (tenant_id, kind, item_id, {', '.join(names)}) "
            f"VALUES (%s, %s, %s, {', '.join(['%s'] * len(names))}) "
            "ON CONFLICT (tenant_id, kind, item_id) DO UPDATE SET "
            + ", ".join(f"{n} = EXCLUDED.{n}" for n in names)
            + ", rev = decision_owners.rev + 1, updated_at = now()",
            (self.tenant, kind, item_id, *sets.values()),
        )

    # ─── what expired ────────────────────────────────────────────────────

    def dismiss(self, kind: str, item_id: str, actor: str) -> None:
        """Put an expired item away. Its own row is not changed."""
        with self.ops.transaction() as cur:
            row = self._lock(cur, kind, item_id)
            if row["state"] != "expired":
                raise Conflict("Only an expired item can be dismissed.")
            if row["dismissed_at"] is None:
                self._write(
                    cur, kind, item_id, {"dismissed_at": datetime.now(UTC), "dismissed_by": actor}
                )
                self.ops.audit(cur, item_id, "decision.dismissed", actor, {"kind": kind})

    def renew(self, item_id: str, actor: str) -> str:
        """Propose an expired action again as a new, undecided one. Its id."""
        row = self.get("action", item_id)
        if row is None:
            raise NotFound("There is no such item here.")
        if row["state"] != "expired":
            raise Refused("Only an expired proposal can be proposed again.")
        if not row["renewable"]:
            raise Refused(
                "This proposal may be out of date, so it cannot be proposed again as it is."
            )
        fresh = self.ops.renew(item_id, actor)
        with self.ops.transaction() as cur:
            self._lock(cur, "action", item_id)
            self._write(cur, "action", item_id, {"renewed_as": fresh})
        return fresh

    # ─── group review ────────────────────────────────────────────────────

    def _group_check(self, group: str, item_id: str) -> tuple[dict[str, Any] | None, str]:
        """The item, and why it cannot be decided in this group (empty when it can)."""
        row = self.get("action", item_id)
        if row is None:
            return None, "There is no such item here."
        if row["state"] == "expired":
            return row, "This expired before it was decided."
        if row["state"] == "practice":
            return row, "This is practice activity, not a decision."
        if row["state"] != "open":
            return row, row["reason"] or "Someone already decided this."
        if row["group_key"] != group:
            return row, "This belongs to another group."
        if not row["groupable"]:
            return row, "This has to be decided on its own."
        return row, ""

    @staticmethod
    def _chosen(ids: Iterable[str]) -> list[str]:
        chosen = list(dict.fromkeys(str(i) for i in ids))
        if not chosen:
            raise Refused("Select at least one item.")
        if len(chosen) > MAX_GROUP:
            raise Refused(f"Select at most {MAX_GROUP} items at a time.")
        return chosen

    def preview_group(self, group: str, ids: Iterable[str]) -> list[dict[str, Any]]:
        """What deciding ``ids`` together would cover: per item ``{id, ok,
        message, row}``. Changes nothing."""
        out = []
        for item_id in self._chosen(ids):
            row, why = self._group_check(group, item_id)
            out.append({"id": item_id, "ok": not why, "message": why, "row": row})
        return out

    def decide_group(
        self, group: str, ids: Iterable[str], approved: bool, actor: str
    ) -> list[dict[str, Any]]:
        """Decide each of ``ids`` on its own, checked again now. One that cannot
        be decided is reported and changes nothing for the others."""
        out = []
        for item_id in self._chosen(ids):
            _, why = self._group_check(group, item_id)
            if not why:
                try:
                    self.ops.decide(item_id, approved, actor)
                except Conflict:
                    why = "Someone already decided this, or it just expired."
            out.append({"id": item_id, "settled": not why, "message": why})
        return out

    # ─── a person's own settings ─────────────────────────────────────────

    def settings(self, user_id: str) -> dict[str, Any]:
        with self.ops.transaction() as cur:
            cur.execute(
                "SELECT daily_summary, summary_hour, timezone FROM decision_settings "
                "WHERE tenant_id = %s AND user_id::text = %s",
                (self.tenant, user_id),
            )
            row = cur.fetchone()
        return dict(row) if row else {"daily_summary": False, "summary_hour": 8, "timezone": "UTC"}

    def save_settings(
        self, user_id: str, *, daily_summary: bool, summary_hour: int, timezone: str
    ) -> dict[str, Any]:
        if not _is_uuid(user_id):
            raise Refused("This account cannot receive a daily summary.")
        if not 0 <= summary_hour <= 23:
            raise Refused("Choose an hour from 0 to 23.")
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise Refused("That time zone is not known.") from None
        with self.ops.transaction() as cur:
            cur.execute(
                "INSERT INTO decision_settings "
                "(tenant_id, user_id, daily_summary, summary_hour, timezone) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, user_id) DO UPDATE SET "
                "daily_summary = EXCLUDED.daily_summary, summary_hour = EXCLUDED.summary_hour, "
                "timezone = EXCLUDED.timezone, updated_at = now()",
                (self.tenant, user_id, daily_summary, summary_hour, timezone),
            )
        return self.settings(user_id)


def _title(kind: str, source: dict[str, Any]) -> str:
    if kind == "action":
        return rules.action_title(source["kind"], source["payload"])
    if kind == "task":
        return str(source["question_for_operator"] or source["title"] or "Untitled task")
    text = source["question"] if kind == "question" else source["prompt"]
    return str(text or "").strip() or "No question was recorded"
