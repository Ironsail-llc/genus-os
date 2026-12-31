"""PostgreSQL primitives for recoverable work and reviewable external effects.

All public operations require an explicit tenant. A transaction sets RLS as well
as filtering SQL. Leases are fenced: an expired worker cannot complete a newer
worker's claim. External effects are never retried on an uncertain outcome.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from psycopg2.extras import Json, RealDictCursor

from robothor.db.connection import get_connection
from robothor.events import bus
from robothor.operations.practice import PRACTICE_SQL, is_practice
from robothor.operations.proposer import Proposer, current_proposer

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator


#: The event-bus stream, and the event an approval publishes on it.
OPERATIONS_STREAM = "operations"
ACTION_APPROVED = "operation_action.approved"

#: The most rows one ``list_actions`` call returns.
MAX_LIST_ACTIONS = 1000

#: The most drafts ``list_review`` returns. The Inbox pages through all of them
#: with ``robothor.decisions``; this bounds the older whole-list callers.
MAX_LIST_REVIEW = 500

#: How far back a list of expired items goes. Nothing is deleted: a link to an
#: older item still opens it.
EXPIRED_DAYS = 90


class Conflict(ValueError):  # noqa: N818
    """A stale worker, approval, or conflicting idempotency key."""


class NotPermitted(Conflict):
    """The decider may not decide this action (a member outside the member rule)."""


class BudgetExceeded(ValueError):  # noqa: N818
    """A missing or exhausted spending allowance."""


def digest(payload: Any) -> str:
    """Canonical digest binds authorization to exact, JSON-serializable content.

    Any JSON value, not only a mapping: callers hash lists of observations and
    of evidence ids as well as payload dicts.
    """
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _policy(actor: str) -> tuple[str, str] | None:
    """``(plugin, version)`` for a ``policy:<plugin>:<version>`` actor, else None."""
    prefix, _, rest = actor.partition(":")
    plugin, _, version = rest.partition(":")
    if prefix != "policy" or not plugin.strip() or not version.strip():
        return None
    return plugin, version


class Operations:
    """One tenant's work ledger. Methods never infer a tenant from user input."""

    def __init__(self, tenant_id: str):
        if not tenant_id or not tenant_id.strip():
            raise ValueError("Explicit tenant required")
        self.tenant = tenant_id

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        """Yield a dict cursor under a transaction-local RLS identity."""
        with get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT set_config('app.tenant_id', %s, true)", (self.tenant,))
                yield cur
            conn.commit()

    def audit(
        self,
        cur: Any,
        entity: str,
        event: str,
        actor: str = "system",
        detail: dict[str, Any] | None = None,
    ) -> None:
        """Record transitions transactionally; avoid message bodies in audit details."""
        cur.execute(
            "INSERT INTO operation_audit(tenant_id,entity_id,event,actor,detail) "
            "VALUES(%s,%s,%s,%s,%s)",
            (self.tenant, str(entity), event, actor, Json(detail or {})),
        )

    def enqueue(
        self,
        kind: str,
        key: str,
        payload: dict[str, Any],
        *,
        max_attempts: int = 5,
        deadline_seconds: int = 86400,
        cur: Any = None,
    ) -> str:
        """Idempotently schedule a stage, optionally within the producer transaction."""
        if cur is None:
            with self.transaction() as cursor:
                return self.enqueue(
                    kind,
                    key,
                    payload,
                    max_attempts=max_attempts,
                    deadline_seconds=deadline_seconds,
                    cur=cursor,
                )
        if max_attempts < 1 or deadline_seconds < 1:
            raise ValueError("Positive attempts and deadline required")
        job_id = str(uuid4())
        cur.execute(
            "INSERT INTO operation_jobs(id,tenant_id,kind,dedup_key,payload,max_attempts,deadline) "
            "VALUES(%s,%s,%s,%s,%s,%s,now()+%s*interval '1 second') "
            "ON CONFLICT(tenant_id,kind,dedup_key) DO NOTHING RETURNING id",
            (job_id, self.tenant, kind, key, Json(payload), max_attempts, deadline_seconds),
        )
        row = cur.fetchone()
        if row:
            self.audit(cur, job_id, "work.enqueued")
            return str(row["id"])
        cur.execute(
            "SELECT id,payload FROM operation_jobs WHERE tenant_id=%s AND kind=%s AND dedup_key=%s",
            (self.tenant, kind, key),
        )
        row = cur.fetchone()
        if row["payload"] != payload:
            raise Conflict("Idempotency key already has a different payload")
        return str(row["id"])

    def admit_request(self, scope: str, *, limit: int, window_seconds: int) -> bool:
        """Reserve one read attempt in a shared sliding window; failures count.

        The audit record is durable before network I/O. This meters this
        tenant's callers, not unrelated clients using the provider account.
        """
        if not scope or limit < 1 or window_seconds < 1:
            raise ValueError("Request scope and positive limits required")
        with self.transaction() as cur:
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                (self.tenant + ":request:" + scope,),
            )
            cur.execute(
                "SELECT count(*) AS n FROM operation_audit WHERE tenant_id=%s AND entity_id=%s "
                "AND event='request.admitted' AND created_at>clock_timestamp()-%s*interval '1 second'",
                (self.tenant, scope, window_seconds),
            )
            if cur.fetchone()["n"] >= limit:
                return False
            cur.execute(
                "INSERT INTO operation_audit(tenant_id,entity_id,event,actor,created_at) "
                "VALUES(%s,%s,'request.admitted','system',clock_timestamp())",
                (self.tenant, scope),
            )
            return True

    def claim(self, kind: str, *, lease_seconds: int = 900) -> dict[str, Any] | None:
        """Claim one ready job with SKIP LOCKED; retire exhausted/expired jobs."""
        if lease_seconds < 1:
            raise ValueError("Positive lease required")
        with self.transaction() as cur:
            cur.execute(
                "UPDATE operation_jobs SET status='failed', error='deadline or attempts exhausted' "
                "WHERE tenant_id=%s AND kind=%s AND (status='pending' OR "
                "(status='running' AND lease_until<now())) AND (deadline<=now() OR attempts>=max_attempts)",
                (self.tenant, kind),
            )
            cur.execute(
                "SELECT id FROM operation_jobs WHERE tenant_id=%s AND kind=%s "
                "AND available_at<=now() AND deadline>now() AND attempts<max_attempts "
                "AND (status='pending' OR (status='running' AND lease_until<now())) "
                "ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1",
                (self.tenant, kind),
            )
            row = cur.fetchone()
            if not row:
                return None
            token = str(uuid4())
            cur.execute(
                "UPDATE operation_jobs SET status='running',attempts=attempts+1,lease_token=%s,"
                "lease_until=now()+%s*interval '1 second',updated_at=now() WHERE id=%s AND tenant_id=%s RETURNING *",
                (token, lease_seconds, row["id"], self.tenant),
            )
            claimed = dict(cur.fetchone())
            self.audit(cur, str(row["id"]), "work.claimed")
            return claimed

    def complete(self, job_id: str, token: str, result: dict[str, Any], *, cur: Any = None) -> None:
        """Complete a current lease, atomically with domain writes when supplied a cursor."""
        if cur is None:
            with self.transaction() as cursor:
                return self.complete(job_id, token, result, cur=cursor)
        cur.execute(
            "UPDATE operation_jobs SET status='completed',result=%s,updated_at=now() "
            "WHERE tenant_id=%s AND id=%s AND lease_token=%s AND status='running' AND lease_until>clock_timestamp()",
            (Json(result), self.tenant, job_id, token),
        )
        if cur.rowcount != 1:
            raise Conflict("Work lease expired or replaced")
        self.audit(cur, job_id, "work.completed")
        return None

    def checkpoint(self, job_id: str, token: str, payload: dict[str, Any]) -> None:
        """Persist paid work before domain commit; a replacement may reuse it.

        The active lease fences writes. A checkpoint cannot change in place;
        completion replaces it with the final receipt in the domain transaction.
        """
        with self.transaction() as cur:
            cur.execute(
                "UPDATE operation_jobs SET result=%s,updated_at=now() "
                "WHERE tenant_id=%s AND id=%s AND lease_token=%s AND status='running' "
                "AND lease_until>clock_timestamp() AND (result IS NULL OR result=%s)",
                (Json(payload), self.tenant, job_id, token, Json(payload)),
            )
            if cur.rowcount != 1:
                raise Conflict("Work lease expired, replaced, or checkpoint changed")
            self.audit(cur, job_id, "work.checkpointed")

    def defer(
        self,
        job_id: str,
        token: str,
        reason: str,
        *,
        delay_seconds: int = 60,
        busy: bool = False,
    ) -> None:
        """Retry a known-safe stage; busy admission does not consume an attempt."""
        with self.transaction() as cur:
            cur.execute(
                "UPDATE operation_jobs SET status='pending',error=%s,lease_token=NULL,lease_until=NULL,"
                "attempts=attempts-%s,available_at=now()+%s*interval '1 second',updated_at=now() "
                "WHERE tenant_id=%s AND id=%s AND lease_token=%s AND status='running' AND lease_until>now()",
                (reason[:500], int(busy), max(1, delay_seconds), self.tenant, job_id, token),
            )
            if cur.rowcount != 1:
                raise Conflict("Work lease expired or replaced")

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        """Read a job only within this tenant."""
        with self.transaction() as cur:
            cur.execute(
                "SELECT * FROM operation_jobs WHERE tenant_id=%s AND id=%s", (self.tenant, job_id)
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def set_budget(self, scope: str, limit: int, *, cur: Any = None) -> None:
        """Set a finite allowance; reducing it never erases consumption."""
        if type(limit) is not int or limit < 0:
            raise ValueError("Budget must be nonnegative integer micro-USD")
        if cur is None:
            with self.transaction() as cursor:
                return self.set_budget(scope, limit, cur=cursor)
        cur.execute(
            "INSERT INTO operation_budgets(tenant_id,scope,limit_units) VALUES(%s,%s,%s) "
            "ON CONFLICT(tenant_id,scope) DO UPDATE SET limit_units=EXCLUDED.limit_units",
            (self.tenant, scope, limit),
        )
        self.audit(cur, scope, "budget.configured", detail={"limit_units": limit})
        return None

    def reserve(self, scope: str, key: str, amount: int) -> str:
        """Serialize reservations against a scope, including concurrent children."""
        return self.reserve_many([scope], key, amount)[0]

    def reserve_many(
        self,
        scopes: Iterable[str],
        key: str,
        amount: int,
        *,
        active_only: bool = False,
        cur: Any = None,
    ) -> list[str]:
        """Reserve every scope together, or none. Lock scopes in canonical order.

        A caller supplying a cursor must roll back the transaction on failure.
        ``active_only`` prevents a settled idempotency key from authorizing more
        work; ordinary replay can still retrieve its original reservation IDs.
        """
        if type(amount) is not int or amount < 0:
            raise ValueError("Reservation must be nonnegative integer micro-USD")
        scopes = sorted(set(scopes))
        if not scopes or any(not scope for scope in scopes):
            raise ValueError("At least one budget scope required")
        if cur is None:
            with self.transaction() as cursor:
                return self.reserve_many(scopes, key, amount, active_only=active_only, cur=cursor)
        reservations = []
        for scope in scopes:
            cur.execute(
                "SELECT * FROM operation_budgets WHERE tenant_id=%s AND scope=%s FOR UPDATE",
                (self.tenant, scope),
            )
            budget = cur.fetchone()
            if not budget:
                raise BudgetExceeded("No configured budget")
            cur.execute(
                "SELECT * FROM operation_reservations WHERE tenant_id=%s AND scope=%s AND dedup_key=%s",
                (self.tenant, scope, key),
            )
            existing = cur.fetchone()
            if existing:
                if existing["reserved_units"] != amount:
                    raise Conflict("Reservation key reused with a different amount")
                if active_only and existing["actual_units"] is not None:
                    raise Conflict("Settled reservation cannot authorize new work")
                reservations.append(str(existing["id"]))
                continue
            if budget["spent_units"] + budget["reserved_units"] + amount > budget["limit_units"]:
                raise BudgetExceeded("Spending allowance exhausted")
            reservation = str(uuid4())
            cur.execute(
                "INSERT INTO operation_reservations(id,tenant_id,scope,dedup_key,reserved_units) "
                "VALUES(%s,%s,%s,%s,%s)",
                (reservation, self.tenant, scope, key, amount),
            )
            cur.execute(
                "UPDATE operation_budgets SET reserved_units=reserved_units+%s WHERE tenant_id=%s AND scope=%s",
                (amount, self.tenant, scope),
            )
            reservations.append(reservation)
        return reservations

    def settle(self, reservation: str, actual: int) -> None:
        """Record consumption once, retaining overruns so future calls stop."""
        self.settle_many([reservation], actual)

    def settle_many(self, reservations: Iterable[str], actual: int) -> None:
        """Settle a group atomically, preserving each scope on conflict or crash."""
        if type(actual) is not int or actual < 0:
            raise ValueError("Actual spend must be nonnegative integer micro-USD")
        reservations = sorted({str(r) for r in reservations})
        if not reservations:
            raise ValueError("At least one reservation required")
        with self.transaction() as cur:
            cur.execute(
                "SELECT * FROM operation_reservations WHERE tenant_id=%s AND id=ANY(%s::uuid[]) "
                "ORDER BY id FOR UPDATE",
                (self.tenant, reservations),
            )
            rows = cur.fetchall()
            if len(rows) != len(reservations):
                raise Conflict("Unknown reservation")
            if any(row["actual_units"] not in (None, actual) for row in rows):
                raise Conflict("Reservation already settled")
            # All settlement paths lock reservation rows before budget rows;
            # scope order also matches multi-scope admission and configuration.
            cur.execute(
                "SELECT scope FROM operation_budgets WHERE tenant_id=%s AND scope=ANY(%s) "
                "ORDER BY scope FOR UPDATE",
                (self.tenant, sorted({row["scope"] for row in rows})),
            )
            for row in rows:
                if row["actual_units"] is not None:
                    continue
                cur.execute(
                    "UPDATE operation_budgets SET reserved_units=reserved_units-%s,spent_units=spent_units+%s "
                    "WHERE tenant_id=%s AND scope=%s",
                    (row["reserved_units"], actual, self.tenant, row["scope"]),
                )
                cur.execute(
                    "UPDATE operation_reservations SET actual_units=%s WHERE tenant_id=%s AND id=%s",
                    (actual, self.tenant, row["id"]),
                )

    def receive(
        self, provider: str, event_id: str, payload: dict[str, Any], *, cur: Any = None
    ) -> bool:
        """Durably accept a provider event once; processing occurs separately."""
        if cur is None:
            with self.transaction() as cursor:
                return self.receive(provider, event_id, payload, cur=cursor)
        return self._receive(cur, provider, event_id, payload)

    def _receive(self, cur: Any, provider: str, event_id: str, payload: dict[str, Any]) -> bool:
        cur.execute(
            "INSERT INTO operation_inbox(tenant_id,provider,event_id,payload) VALUES(%s,%s,%s,%s) "
            "ON CONFLICT DO NOTHING",
            (self.tenant, provider, event_id, Json(payload)),
        )
        if cur.rowcount == 1:
            return True
        cur.execute(
            "SELECT payload FROM operation_inbox WHERE tenant_id=%s AND provider=%s AND event_id=%s",
            (self.tenant, provider, event_id),
        )
        if cur.fetchone()["payload"] != payload:
            raise Conflict("Provider event identity reused with different content")
        return False

    def propose(
        self,
        kind: str,
        key: str,
        payload: dict[str, Any],
        *,
        expires_seconds: int | None = None,
        proposed_by: str | None = None,
        proposer: Proposer | None = None,
        groupable: bool = False,
        renewable: bool = False,
        cur: Any = None,
    ) -> str:
        """Create an immutable draft. Changed content needs a new key and approval.

        ``proposed_by`` names the plugin that proposes; only that plugin's
        policy actor may later decide the draft. A key stays bound to its
        proposer as well as its content.

        ``proposer`` (default: the run this is called in,
        ``robothor.operations.proposer``) records ``proposed_by_run_id``,
        ``proposed_for_user_id`` and ``room_id``. When ``expires_seconds`` is
        omitted and ``room_id`` names a ``review`` workspace, the workspace's
        ``default_action_expiry_seconds`` (default 48h, max 7d) is applied
        automatically. A replayed key keeps the attribution of its first
        proposal.

        ``groupable`` declares that a person may decide this draft together
        with others of its kind; ``renewable`` that proposing it again
        unchanged after it expired is safe (nothing in it goes stale). Both
        default to no, and a send is never decided in a group whatever it says
        (``robothor.decisions.rules``).
        """
        if proposed_by is not None and not proposed_by.strip():
            raise ValueError("Proposer must be a plugin name or None")
        if cur is None:
            with self.transaction() as cursor:
                return self.propose(
                    kind,
                    key,
                    payload,
                    expires_seconds=expires_seconds,
                    proposed_by=proposed_by,
                    proposer=proposer,
                    groupable=groupable,
                    renewable=renewable,
                    cur=cursor,
                )
        who = proposer if proposer is not None else current_proposer()
        effective_expiry = 86400 if expires_seconds is None else expires_seconds
        if expires_seconds is None and who and who.room_id:
            cur.execute(
                "SELECT kind, settings FROM rooms WHERE tenant_id=%s AND id=%s",
                (self.tenant, who.room_id),
            )
            room_row = cur.fetchone()
            if room_row and room_row.get("kind") == "review":
                settings = room_row.get("settings") or {}
                raw_exp = settings.get("default_action_expiry_seconds")
                if (
                    isinstance(raw_exp, int)
                    and not isinstance(raw_exp, bool)
                    and 300 <= raw_exp <= 604800
                ):
                    effective_expiry = raw_exp
                else:
                    effective_expiry = 172800
        action = str(uuid4())
        cur.execute(
            "INSERT INTO operation_actions"
            "(id,tenant_id,kind,dedup_key,payload,payload_hash,expires_at,proposed_by,"
            "proposed_by_run_id,proposed_for_user_id,room_id,groupable,renewable) "
            "VALUES(%s,%s,%s,%s,%s,%s,now()+%s*interval '1 second',%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT DO NOTHING RETURNING id",
            (
                action,
                self.tenant,
                kind,
                key,
                Json(payload),
                digest(payload),
                effective_expiry,
                proposed_by,
                who.run_id if who else None,
                who.user_id if who else None,
                who.room_id if who else None,
                bool(groupable),
                bool(renewable),
            ),
        )
        row = cur.fetchone()
        if row:
            self.audit(
                cur, action, "action.proposed", f"plugin:{proposed_by}" if proposed_by else "system"
            )
            return action
        cur.execute(
            "SELECT id,payload_hash,proposed_by FROM operation_actions "
            "WHERE tenant_id=%s AND kind=%s AND dedup_key=%s",
            (self.tenant, kind, key),
        )
        row = cur.fetchone()
        if row["payload_hash"] != digest(payload):
            raise Conflict("Draft key already bound to different content")
        if row["proposed_by"] != proposed_by:
            raise Conflict("Draft key already bound to a different proposer")
        return str(row["id"])

    def list_review(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        """Drafts still waiting on a human verdict: in review, not expired, and
        not practice (``robothor.operations.practice``). At most
        ``MAX_LIST_REVIEW``, soonest to expire first."""
        with self.transaction() as cur:
            cur.execute(
                "SELECT id,kind,payload,room_id,created_at,expires_at FROM operation_actions "
                f"a WHERE tenant_id=%s AND status='review' AND expires_at>now() AND NOT {PRACTICE_SQL} "
                "ORDER BY expires_at LIMIT %s",
                (self.tenant, MAX_LIST_REVIEW if limit is None else limit),
            )
            return [dict(row) for row in cur.fetchall()]

    def get_action(self, action: str) -> dict[str, Any] | None:
        """Read one action only within this tenant."""
        with self.transaction() as cur:
            cur.execute(
                "SELECT * FROM operation_actions WHERE tenant_id=%s AND id=%s",
                (self.tenant, action),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def renew(self, action: str, actor: str) -> str:
        """Propose an expired draft again, unchanged, as a new draft.

        The old row stays as it is and can never be approved. The new one is in
        review with its own id and the same payload, proposer and attribution,
        and it needs its own verdict. It lives as long as the first did, from
        one hour to seven days. Idempotent: an expired draft is proposed again
        once, whoever asks. The caller checks that its kind may be renewed.
        """
        with self.transaction() as cur:
            cur.execute(
                "SELECT * FROM operation_actions WHERE tenant_id=%s AND id=%s AND status='review' "
                "AND expires_at<=now() FOR UPDATE",
                (self.tenant, action),
            )
            row = cur.fetchone()
            if row is None or is_practice(row["payload"]):
                raise Conflict("Only an expired, undecided draft can be proposed again")
            lifetime = (row["expires_at"] - row["created_at"]).total_seconds()
            fresh = self.propose(
                row["kind"],
                f"renewed:{action}",
                row["payload"],
                expires_seconds=int(min(max(lifetime, 3600), 7 * 86400)),
                proposed_by=row["proposed_by"],
                proposer=Proposer(
                    run_id=row["proposed_by_run_id"],
                    user_id=str(row["proposed_for_user_id"] or "") or None,
                    room_id=str(row["room_id"] or "") or None,
                ),
                groupable=row["groupable"],
                renewable=row["renewable"],
                cur=cur,
            )
            self.audit(cur, action, "action.renewed", actor, {"renewed_as": fresh})
            return fresh

    def decide(
        self,
        action: str,
        approved: bool,
        actor: str,
        *,
        member_check: Callable[[Any, dict[str, Any]], dict[str, Any] | bool | None] | None = None,
        shared_workspace_member: bool = False,
        cur: Any = None,
        announce: bool = True,
    ) -> dict[str, Any] | None:
        """Persist a decision by an operator, a member, or the proposing plugin's policy.

        ``operator:<id>`` is a human; the caller must authenticate it before
        entry. ``policy:<plugin>:<version>`` is an automated rule and may decide
        only drafts that ``<plugin>`` proposed. ``member:<user id>`` is a
        non-operator deciding their own action: it needs ``member_check``,
        called under the draft's row lock with ``(cursor, row)``, which returns
        the audit detail (truthy) when the member rule still holds; the draft
        must also have been proposed for that user (or bound to a shared review
        workspace when ``shared_workspace_member=True`` and ``room_id`` is set).
        Otherwise ``NotPermitted``. A practice draft
        (``robothor.operations.practice``) is refused to every person; only its
        own policy may settle it. An approval publishes
        ``operation_action.approved`` on the ``operations`` stream once it has
        committed (or returns the announcement payload when running inside a
        caller-owned cursor ``cur`` so the caller publishes post-commit).
        """
        policy = _policy(actor)
        member = actor.partition(":")[2] if actor.startswith("member:") else None
        if member is not None and (not member or member_check is None):
            raise NotPermitted("A member decision needs the member rule")
        if policy is None and member is None and not actor.startswith("operator:"):
            raise Conflict("Human operator decision required")

        if cur is None:
            with self.transaction() as own_cur:
                notice = self.decide(
                    action,
                    approved,
                    actor,
                    member_check=member_check,
                    shared_workspace_member=shared_workspace_member,
                    cur=own_cur,
                    announce=False,
                )
            if approved and announce and notice is not None:
                self._announce_approval(
                    notice["action_id"], notice["kind"], notice["proposed_by"], actor
                )
            return notice

        cur.execute(
            "SELECT id,kind,payload,proposed_by,proposed_for_user_id,room_id FROM operation_actions "
            "WHERE tenant_id=%s AND id=%s AND status='review' AND expires_at>now() FOR UPDATE",
            (self.tenant, action),
        )
        row = cur.fetchone()
        if not row:
            raise Conflict("Draft is missing, expired, or already decided")
        if policy is not None and row["proposed_by"] != policy[0]:
            raise Conflict("A policy may decide only its own plugin's drafts")
        if policy is None and is_practice(row["payload"]):
            raise Conflict("A practice draft is not a decision")
        detail: dict[str, Any] | None = None
        if member is not None and member_check is not None:
            if shared_workspace_member:
                if not row.get("room_id"):
                    raise NotPermitted(
                        "A shared workspace member may decide only a room-bound action"
                    )
            elif str(row["proposed_for_user_id"] or "") != member:
                raise NotPermitted("A member may decide only an action proposed for them")
            checked = member_check(cur, dict(row))
            if not checked:
                raise NotPermitted("The member rule does not allow this decision")
            detail = dict(checked) if isinstance(checked, dict) else None
        cur.execute(
            "UPDATE operation_actions SET status=%s,approved_hash=payload_hash,decided_by=%s,decided_at=now() "
            "WHERE tenant_id=%s AND id=%s AND status='review' AND expires_at>now()",
            ("approved" if approved else "rejected", actor, self.tenant, action),
        )
        if cur.rowcount != 1:
            raise Conflict("Draft is missing, expired, or already decided")
        if policy:
            detail = {"policy": policy[0], "version": policy[1]}
        self.audit(cur, action, "action.approved" if approved else "action.rejected", actor, detail)
        if approved:
            return {
                "action_id": action,
                "kind": row["kind"],
                "proposed_by": row["proposed_by"],
            }
        return None

    def _announce_approval(self, action: str, kind: str, proposer: str | None, actor: str) -> None:
        """Tell hook workflows a committed approval is ready to execute.

        Best effort, like every bus producer: a lost event leaves the action
        approved, and a cron sweep calling ``claim_action`` still finds it.
        """
        bus.publish(
            OPERATIONS_STREAM,
            ACTION_APPROVED,
            {"action_id": action, "kind": kind, "tenant_id": self.tenant, "proposed_by": proposer},
            source="operations",
            actor=actor,
            tenant_id=self.tenant,
        )

    def list_actions(
        self,
        *,
        kinds: Iterable[str] | None = None,
        status: str | None = None,
        proposed_by: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """This tenant's actions, newest first, narrowed by any filter given."""
        if type(limit) is not int or not 1 <= limit <= MAX_LIST_ACTIONS:
            raise ValueError(f"Limit must be an integer from 1 to {MAX_LIST_ACTIONS}")
        kind_list = None if kinds is None else sorted(set(kinds))
        with self.transaction() as cur:
            cur.execute(
                "SELECT * FROM operation_actions WHERE tenant_id=%s "
                "AND (%s::text[] IS NULL OR kind=ANY(%s::text[])) "
                "AND (%s::text IS NULL OR status=%s) "
                "AND (%s::text IS NULL OR proposed_by=%s) "
                "ORDER BY created_at DESC, id LIMIT %s",
                (
                    self.tenant,
                    kind_list,
                    kind_list,
                    status,
                    status,
                    proposed_by,
                    proposed_by,
                    limit,
                ),
            )
            return [dict(row) for row in cur.fetchall()]

    def claim_action(
        self, *, kind: str | None = None, lease_seconds: int = 120
    ) -> dict[str, Any] | None:
        """Claim an approved exact action. Expired sends become UNKNOWN, never ready."""
        with self.transaction() as cur:
            self._expire_leases(cur)
            cur.execute(
                "SELECT * FROM operation_actions WHERE tenant_id=%s AND status='approved' "
                "AND expires_at>now() AND (%s IS NULL OR kind=%s) "
                "ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1",
                (self.tenant, kind, kind),
            )
            row = cur.fetchone()
            return self._lease(cur, row, lease_seconds) if row else None

    def claim_action_by_id(self, action: str, *, lease_seconds: int = 120) -> dict[str, Any] | None:
        """Claim one named approved action, fenced exactly as ``claim_action`` is.

        None when the action is not approved, has expired, belongs to another
        tenant, or another executor holds it.
        """
        with self.transaction() as cur:
            self._expire_leases(cur)
            cur.execute(
                "SELECT * FROM operation_actions WHERE tenant_id=%s AND id=%s "
                "AND status='approved' AND expires_at>now() FOR UPDATE SKIP LOCKED",
                (self.tenant, action),
            )
            row = cur.fetchone()
            return self._lease(cur, row, lease_seconds) if row else None

    def refuse_changed_approval(self, action: str, reason: str) -> bool:
        """Settle an approved action whose payload no longer matches what was
        approved: ``cancelled``, never claimable again, the reason on its
        receipt. False when it is not such an action."""
        with self.transaction() as cur:
            cur.execute(
                "SELECT payload,approved_hash FROM operation_actions WHERE tenant_id=%s AND id=%s "
                "AND status='approved' FOR UPDATE",
                (self.tenant, action),
            )
            row = cur.fetchone()
            if row is None or digest(row["payload"]) == row["approved_hash"]:
                return False
            cur.execute(
                "UPDATE operation_actions SET status='cancelled',receipt=%s "
                "WHERE tenant_id=%s AND id=%s",
                (Json({"error": reason}), self.tenant, action),
            )
            self.audit(
                cur,
                action,
                "action.cancelled",
                "system",
                {"reason": reason[:500], "previous_status": "approved"},
            )
            return True

    def cancel_expired_approvals(self, kind: str, reason: str) -> list[str]:
        """Settle approved actions of ``kind`` that expired before anyone
        executed them: ``cancelled``, the reason on the receipt."""
        with self.transaction() as cur:
            cur.execute(
                "UPDATE operation_actions SET status='cancelled',receipt=%s "
                "WHERE tenant_id=%s AND kind=%s AND status='approved' AND expires_at<=now() "
                "RETURNING id",
                (Json({"error": reason}), self.tenant, kind),
            )
            ids = [str(r["id"]) for r in cur.fetchall()]
            for action in ids:
                self.audit(
                    cur,
                    action,
                    "action.cancelled",
                    "system",
                    {"reason": reason[:500], "previous_status": "approved"},
                )
            return ids

    def expire_leases(self) -> None:
        """Move executions whose lease ran out to ``unknown`` (never ready again)."""
        with self.transaction() as cur:
            self._expire_leases(cur)

    def _expire_leases(self, cur: Any) -> None:
        cur.execute(
            "UPDATE operation_actions SET status='unknown' WHERE tenant_id=%s "
            "AND status='executing' AND lease_until<now()",
            (self.tenant,),
        )

    def _lease(self, cur: Any, row: Any, lease_seconds: int) -> dict[str, Any]:
        """Move a locked approved row to executing under a fresh lease token."""
        if digest(row["payload"]) != row["approved_hash"]:
            raise Conflict("Approved payload changed")
        token = str(uuid4())
        cur.execute(
            "UPDATE operation_actions SET status='executing',lease_token=%s,"
            "lease_until=now()+%s*interval '1 second' WHERE tenant_id=%s AND id=%s",
            (token, lease_seconds, self.tenant, row["id"]),
        )
        claimed = dict(row)
        claimed["lease_token"] = token
        claimed["status"] = "executing"
        self.audit(cur, str(row["id"]), "action.claimed")
        return claimed

    def cancel_action(
        self,
        action: str,
        reason: str,
        *,
        proposed_by: str | None = None,
        actor: str | None = None,
        cur: Any = None,
        room_id: str | None = None,
    ) -> None:
        """Withdraw a draft or an unclaimed approval: superseded or refused.

        A plugin's action is withdrawn by its proposer: ``proposed_by`` must
        name it. An action proposed without one is withdrawn only by a named
        human, ``actor="operator:<id>"`` (or a verified ``member:<id>`` when
        ``room_id`` matches ``operation_actions.room_id`` inside a review
        decision transaction), which the audit records. Claimed and settled
        actions cannot be cancelled; an executor records its own outcome with
        ``finish_action``.
        """
        if not reason or not reason.strip():
            raise ValueError("Cancellation reason required")
        if cur is None:
            with self.transaction() as own_cur:
                self.cancel_action(
                    action,
                    reason,
                    proposed_by=proposed_by,
                    actor=actor,
                    cur=own_cur,
                    room_id=room_id,
                )
            return
        cur.execute(
            "SELECT status,proposed_by,room_id FROM operation_actions WHERE tenant_id=%s AND id=%s "
            "FOR UPDATE",
            (self.tenant, action),
        )
        row = cur.fetchone()
        if not row:
            raise Conflict("Action is missing")
        if row["proposed_by"] is not None:
            is_review_human_cancel = (
                proposed_by is None
                and room_id is not None
                and str(row.get("room_id") or "") == room_id
                and (
                    (actor or "").startswith("operator:")
                    or (
                        (actor or "").startswith("member:")
                        and bool((actor or "").partition(":")[2])
                    )
                )
            )
            if is_review_human_cancel:
                audited = str(actor)
            elif proposed_by == row["proposed_by"]:
                audited = f"plugin:{proposed_by}"
            else:
                raise Conflict("Only the proposer may cancel an action")
        else:
            is_room_member = (
                room_id is not None
                and str(row.get("room_id") or "") == room_id
                and (actor or "").startswith("member:")
                and bool((actor or "").partition(":")[2])
            )
            is_review_refresh = (
                room_id is not None
                and str(row.get("room_id") or "") == room_id
                and actor == "system:review_refresh"
                and row["status"] == "review"
            )
            if proposed_by is not None or not (
                (actor or "").startswith("operator:") or is_room_member or is_review_refresh
            ):
                raise Conflict("Human operator decision required")
            audited = str(actor)
        if row["status"] not in {"review", "approved"}:
            raise Conflict("Only a draft or an unclaimed approval can be cancelled")
        cur.execute(
            "UPDATE operation_actions SET status='cancelled' WHERE tenant_id=%s AND id=%s",
            (self.tenant, action),
        )
        self.audit(
            cur,
            action,
            "action.cancelled",
            audited,
            {"reason": reason[:500], "previous_status": row["status"]},
        )

    def finish_action(
        self,
        action: str,
        token: str,
        status: str,
        receipt: dict[str, Any],
        *,
        cur: Any = None,
    ) -> None:
        """Record evidence about a claimed effect without permitting blind retries."""
        if status not in {"completed", "unknown", "cancelled", "failed"}:
            raise ValueError("Invalid action outcome")
        if status == "completed" and not receipt.get("id"):
            raise Conflict("Provider acknowledgement ID required")
        if cur is None:
            with self.transaction() as cursor:
                return self.finish_action(action, token, status, receipt, cur=cursor)
        cur.execute(
            "UPDATE operation_actions SET status=%s,receipt=%s WHERE tenant_id=%s AND id=%s "
            "AND lease_token=%s AND status='executing' AND (%s != 'completed' OR lease_until>now())",
            (status, Json(receipt), self.tenant, action, token, status),
        )
        if cur.rowcount != 1:
            raise Conflict("Action is no longer owned by this executor")
        self.audit(cur, action, "action." + status)
        return None
