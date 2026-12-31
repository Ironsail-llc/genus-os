"""Durable human-in-the-loop approvals for workflow steps.

The engine's existing approval path (``permission_escalation.py``) holds a
pending question in an ``asyncio.Event`` inside a process-local dict. That is
the right shape for "the agent is mid-run and the operator is at the
keyboard": sub-minute, interactive, and denying on timeout is safe because the
operator is there to retry.

It is the wrong shape for a workflow that asks "send this to the board?" and
waits overnight. The process restarts, the dict is empty, and the question is
gone with no row, no log, and no page — the run just reports a step failure
whose real cause is unrecoverable from stored data.

Here the question is a ROW. It survives restarts, it can be answered from any
channel (CLI, tool, dashboard), and every outcome — including "nobody
answered in time" — is written down rather than inferred from an absence.

    from robothor.engine.approvals import request_approval, decide_approval

    req = request_approval(run_id=..., step_id="confirm-send", prompt="...")
    ...
    decide_approval(run_id, "confirm-send", ApprovalDecision.APPROVED,
                    decided_by="operator")
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from robothor.constants import DEFAULT_TENANT

if TYPE_CHECKING:
    from robothor.engine.models import WorkflowRun

logger = logging.getLogger(__name__)

# Read-side cap for the driver queries. A tick that finds more decided
# approvals than this resumes the rest on the next tick rather than holding a
# cursor open across an unbounded resume loop.
_DRIVER_BATCH = 100

# The older approval driver left a run awaiting its gate until every later
# step finished. A stopped worker can therefore leave a decided gate with a
# completed or in-flight effect while the run still looks resumable. Use the
# same evidence boundary both when paging decisions and when claiming a run.
# A step dispatched before the decision (such as the original prepare step)
# is ordinary prior history, not evidence that the decision was consumed.
# A retried approval read can also leave a closed, failed attempt before
# the question was first saved. It could not have consumed that decision.
_UNTOUCHED_DECIDED_GATE_SQL = """a.decided_at IS NOT NULL AND NOT r.resume_dispatched
    AND EXISTS (
      SELECT 1 FROM workflow_run_steps AS gate_wait
       WHERE gate_wait.run_id = r.id AND gate_wait.step_id = a.step_id
         AND gate_wait.step_type = 'approval' AND gate_wait.status = 'waiting'
    )
    AND NOT EXISTS (
      SELECT 1 FROM workflow_run_steps AS progress
       WHERE progress.run_id = r.id AND (
         (progress.step_id = a.step_id
          AND NOT (progress.step_type = 'approval' AND (
              progress.status = 'waiting'
              OR (progress.status = 'failed' AND progress.created_at < a.created_at
                  AND progress.completed_at IS NOT NULL AND progress.completed_at < a.decided_at)
          )))
         OR (progress.step_id <> a.step_id
             AND progress.created_at >= a.decided_at)
       )
    )"""


class ApprovalDecision(StrEnum):
    """Terminal states. ``PENDING`` is deliberately absent — it is what a row
    starts as, never something anyone decides."""

    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


@dataclass
class ApprovalRequest:
    """One pending or settled question about one workflow step."""

    id: str
    tenant_id: str
    run_id: str
    workflow_id: str
    step_id: str
    prompt: str
    detail: str
    status: str
    expires_at: datetime
    created_at: datetime
    decided_by: str | None = None
    decided_at: datetime | None = None
    decision_note: str | None = None
    # True only for the caller whose INSERT actually created the row. Not
    # persisted — it is a fact about THIS call, and it is what stops a
    # resumed run from paging the operator a second time about a question
    # they are already looking at.
    newly_created: bool = False

    @property
    def is_pending(self) -> bool:
        return self.status == "pending"

    @property
    def outcome(self) -> str:
        """``status``, or ``expired`` from the deadline on: nobody can answer
        any more, even before the driver has stamped the row."""
        if self.is_pending and self.expires_at <= datetime.now(UTC):
            return ApprovalDecision.EXPIRED.value
        return self.status

    @property
    def approved(self) -> bool:
        return self.status == "approved"


_COLUMNS = (
    "id, tenant_id, run_id, workflow_id, step_id, prompt, detail, status, "
    "expires_at, created_at, decided_by, decided_at, decision_note"
)


def _row(r: Any) -> ApprovalRequest:
    return ApprovalRequest(
        id=str(r[0]),
        tenant_id=r[1],
        run_id=str(r[2]),
        workflow_id=r[3],
        step_id=r[4],
        prompt=r[5],
        detail=r[6],
        status=r[7],
        expires_at=r[8],
        created_at=r[9],
        decided_by=r[10],
        decided_at=r[11],
        decision_note=r[12],
    )


def request_approval(
    *,
    run_id: str,
    workflow_id: str,
    step_id: str,
    prompt: str,
    detail: str = "",
    timeout_hours: int = 24,
    tenant_id: str = DEFAULT_TENANT,
) -> ApprovalRequest:
    """Ask, or return the question already asked for this (run, step).

    Idempotent by construction. A resumed run re-enters the same step and
    must find the SAME question — including one that has already been
    answered — because re-asking would page the operator once per restart and
    would let a crash loop reopen a decision they already made.
    """
    from robothor.db.connection import get_connection

    with get_connection() as conn:
        cur = conn.cursor()
        req = request_approval_in_transaction(
            cur,
            run_id=run_id,
            workflow_id=workflow_id,
            step_id=step_id,
            prompt=prompt,
            detail=detail,
            timeout_hours=timeout_hours,
            tenant_id=tenant_id,
        )
        conn.commit()
        # Keep the standalone API's post-commit read. A decision can arrive
        # immediately after publication, and the caller should see it.
        cur.execute(
            f"SELECT {_COLUMNS} FROM workflow_approvals WHERE run_id = %s AND step_id = %s",
            (run_id, step_id),
        )
        row = cur.fetchone()

    if row is None:
        raise RuntimeError(f"approval row vanished for {workflow_id}:{step_id}")
    current = _row(row)
    current.newly_created = req.newly_created
    req = current
    if req.newly_created:
        logger.info(
            "Approval requested: workflow=%s step=%s run=%s expires=%s",
            workflow_id,
            step_id,
            run_id,
            req.expires_at.isoformat(),
        )
    return req


def request_approval_in_transaction(
    cur: Any,
    *,
    run_id: str,
    workflow_id: str,
    step_id: str,
    prompt: str,
    detail: str,
    timeout_hours: int,
    tenant_id: str,
) -> ApprovalRequest:
    """Create the workflow's question inside its waiting-step transaction.

    The caller commits the question, step and resumable run together. The
    standalone request_approval API keeps its existing behavior.
    """
    expires_at = datetime.now(UTC) + timedelta(hours=max(1, timeout_hours))
    cur.execute(
        """INSERT INTO workflow_approvals
               (tenant_id, run_id, workflow_id, step_id, prompt, detail, expires_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (run_id, step_id) DO NOTHING""",
        (tenant_id or DEFAULT_TENANT, run_id, workflow_id, step_id, prompt, detail, expires_at),
    )
    created = bool(cur.rowcount)
    cur.execute(
        f"SELECT {_COLUMNS} FROM workflow_approvals WHERE run_id = %s AND step_id = %s",
        (run_id, step_id),
    )
    row = cur.fetchone()
    if row is None:
        raise RuntimeError(f"approval row vanished for {workflow_id}:{step_id}")
    req = _row(row)
    req.newly_created = created
    return req


def get_approval(
    run_id: str, step_id: str, *, tenant_id: str = DEFAULT_TENANT
) -> ApprovalRequest | None:
    """The current state of one question, or None if it was never asked."""
    from robothor.db.connection import get_connection

    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            f"SELECT {_COLUMNS} FROM workflow_approvals "
            "WHERE run_id = %s AND step_id = %s AND tenant_id = %s",
            (run_id, step_id, tenant_id or DEFAULT_TENANT),
        )
        row = cur.fetchone()
    return _row(row) if row else None


def get_approval_by_id(
    approval_id: str, *, tenant_id: str = DEFAULT_TENANT
) -> ApprovalRequest | None:
    """One request by its row id, or None if this tenant never asked it."""
    from robothor.db.connection import get_connection

    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            f"SELECT {_COLUMNS} FROM workflow_approvals WHERE id = %s AND tenant_id = %s",
            (approval_id, tenant_id or DEFAULT_TENANT),
        )
        row = cur.fetchone()
    return _row(row) if row else None


def decide_approval(
    run_id: str,
    step_id: str,
    decision: ApprovalDecision,
    *,
    decided_by: str,
    note: str = "",
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Settle a pending question. True if THIS call is what settled it.

    The ``status = 'pending'`` predicate makes the first decision win: a
    second operator, a double-tap on a Telegram button, or a retried tool
    call all return False and change nothing. Returning False is not an
    error — it means "already decided", which callers should report rather
    than treat as a failure. A question past its deadline is also False, even
    before the driver has stamped it expired: nothing is approved late.
    """
    from robothor.db.connection import get_connection

    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """UPDATE workflow_approvals
                  SET status = %s, decided_by = %s, decided_at = NOW(), decision_note = %s
                WHERE run_id = %s AND step_id = %s AND tenant_id = %s AND status = 'pending'
                  AND expires_at > NOW()""",
            (
                decision.value,
                decided_by,
                note,
                run_id,
                step_id,
                tenant_id or DEFAULT_TENANT,
            ),
        )
        settled = bool(cur.rowcount > 0)
        conn.commit()

    if settled:
        logger.info(
            "Approval %s: run=%s step=%s by=%s",
            decision.value,
            run_id,
            step_id,
            decided_by,
        )
    return settled


def decide_approval_by_id(
    approval_id: str,
    decision: ApprovalDecision,
    *,
    decided_by: str,
    note: str = "",
    tenant_id: str = DEFAULT_TENANT,
) -> bool:
    """Settle a pending question addressed by its row id. See :func:`decide_approval`.

    The ``(run_id, step_id)`` pair is what a *workflow* knows about its own
    gate. A dashboard listing rows knows the id, and asking it to carry a
    composite key through a URL invites the two halves to be recombined wrongly
    by the one caller that formats it by hand. Same first-decision-wins
    predicate; same meaning for False.
    """
    from robothor.db.connection import get_connection

    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """UPDATE workflow_approvals
                  SET status = %s, decided_by = %s, decided_at = NOW(), decision_note = %s
                WHERE id = %s AND tenant_id = %s AND status = 'pending' AND expires_at > NOW()""",
            (decision.value, decided_by, note, approval_id, tenant_id or DEFAULT_TENANT),
        )
        settled = bool(cur.rowcount > 0)
        conn.commit()

    if settled:
        logger.info("Approval %s: id=%s by=%s", decision.value, approval_id, decided_by)
    return settled


def expire_overdue_approvals(*, tenant_id: str = DEFAULT_TENANT) -> list[ApprovalRequest]:
    """Stamp past-deadline questions ``expired`` and return them.

    The row is KEPT. "Nobody answered" is the fact an operator needs when
    they later ask why a workflow aborted, and it is exactly the fact a
    cleanup DELETE would destroy. The caller applies the step's declared
    ``on_timeout`` policy to each returned row; this function only records
    that the clock ran out.
    """
    from robothor.db.connection import get_connection

    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""UPDATE workflow_approvals
                   SET status = 'expired', decided_at = NOW(),
                       decided_by = COALESCE(decided_by, 'timeout')
                 WHERE tenant_id = %s AND status = 'pending' AND expires_at <= NOW()
             RETURNING {_COLUMNS}""",
            (tenant_id or DEFAULT_TENANT,),
        )
        rows = cur.fetchall()
        conn.commit()

    expired = [_row(r) for r in rows]
    for req in expired:
        logger.warning(
            "Approval expired unanswered: workflow=%s step=%s run=%s (asked %s)",
            req.workflow_id,
            req.step_id,
            req.run_id,
            req.created_at.isoformat() if req.created_at else "?",
        )
    return expired


def list_pending_approvals(*, tenant_id: str = DEFAULT_TENANT) -> list[ApprovalRequest]:
    """Open questions, oldest deadline first — what the operator is holding up.

    One past its deadline is left out: it can no longer be answered."""
    return _list("status = 'pending' AND expires_at > NOW()", "expires_at ASC", tenant_id)


def begin_continuation(run: WorkflowRun, step_id: str) -> bool:
    """Admit work only for this claim, and record intent before any effect.

    A worker arriving late after startup recovery cannot act on a new claim.
    Normal step-start writes are best effort, so missing steps do not prove
    that the continuation never ran.
    """
    return _transition_claim(run, step_id, dispatch=True)


def release_continuation(run: WorkflowRun, step_id: str) -> bool:
    """Give back this pickup. A dispatched pickup stays held for review."""
    return _transition_claim(run, step_id, dispatch=False)


def _transition_claim(run: WorkflowRun, step_id: str, *, dispatch: bool) -> bool:
    from robothor.db.connection import get_connection

    change = (
        "SET resume_dispatched = TRUE"
        if dispatch
        else "SET status = 'awaiting_approval', resume_claimed_at = NULL"
    )
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""UPDATE workflow_runs {change}
                WHERE id = %s AND tenant_id = %s AND workflow_id = %s
                  AND status = 'running' AND context->>'_resume_step' = %s
                  AND resume_claimed_at = %s AND (NOT %s OR NOT resume_dispatched)""",
            (run.id, run.tenant_id, run.workflow_id, step_id, run.approval_claimed_at, dispatch),
        )
        moved = int(cur.rowcount) == 1
        conn.commit()
    return moved


def recover_undispatched(*, tenant_id: str) -> int:
    """At boot return only pickup attempts that never crossed admission.

    Even a live command racing this update must win begin_continuation
    first. Once admitted it is never automatically returned here.
    """
    from robothor.db.connection import get_connection

    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE workflow_runs AS r
                  SET status = 'awaiting_approval', resume_claimed_at = NULL
                WHERE r.tenant_id = %s AND r.status = 'running'
                  AND r.resume_claimed_at IS NOT NULL AND NOT r.resume_dispatched
                  AND EXISTS (
                    SELECT 1 FROM workflow_approvals a
                     WHERE a.run_id = r.id AND a.tenant_id = r.tenant_id
                       AND a.workflow_id = r.workflow_id
                       AND a.step_id = r.context->>'_resume_step'
                       AND a.status IN ('approved', 'rejected', 'expired')
                  )""",
            (tenant_id,),
        )
        recovered = int(cur.rowcount)
        conn.commit()
    return recovered


_HELD_DECISION_SQL = f"""a.tenant_id = %s
    AND a.status IN ('approved', 'rejected', 'expired')
    AND EXISTS (
      SELECT 1 FROM workflow_runs AS r
       WHERE r.id = a.run_id AND r.tenant_id = a.tenant_id
         AND r.workflow_id = a.workflow_id
         AND r.context->>'_resume_step' = a.step_id
         AND (
           (r.status = 'awaiting_approval' AND NOT ({_UNTOUCHED_DECIDED_GATE_SQL}))
           OR (r.status = 'timeout' AND r.resume_claimed_at IS NOT NULL)
         )
    )"""


def list_held_approvals(*, tenant_id: str = DEFAULT_TENANT) -> list[ApprovalRequest]:
    """Current decided gates with evidence that prevents automatic pickup."""
    from robothor.db.connection import get_connection

    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT {_COLUMNS} FROM workflow_approvals AS a
                 WHERE {_HELD_DECISION_SQL}
                 ORDER BY a.decided_at, a.id LIMIT %s""",
            (tenant_id or DEFAULT_TENANT, _DRIVER_BATCH),
        )
        return [_row(r) for r in cur.fetchall()]


def get_held_approval(
    run_id: str, step_id: str, *, tenant_id: str = DEFAULT_TENANT
) -> ApprovalRequest | None:
    """Check one current gate without depending on the operator display cap."""
    from robothor.db.connection import get_connection

    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT {_COLUMNS} FROM workflow_approvals AS a
                 WHERE {_HELD_DECISION_SQL} AND a.run_id = %s AND a.step_id = %s
                 LIMIT 1""",
            (tenant_id or DEFAULT_TENANT, run_id, step_id),
        )
        row = cur.fetchone()
    return _row(row) if row else None


def status_after_decision(
    run_id: str, step_id: str, *, tenant_id: str = DEFAULT_TENANT
) -> str | None:
    """A competing worker can pick up the decision before the CLI."""
    from robothor.db.connection import get_connection

    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT r.status FROM workflow_runs AS r
               JOIN workflow_approvals AS a
                 ON a.run_id = r.id AND a.tenant_id = r.tenant_id AND a.workflow_id = r.workflow_id
               WHERE r.tenant_id = %s AND r.id = %s AND a.step_id = %s
                 AND a.status IN ('approved', 'rejected', 'expired')
                 AND (r.status IN ('completed', 'failed', 'timeout', 'cancelled')
                   OR (r.status = 'running' AND r.resume_claimed_at >= a.decided_at)
                   OR (r.status = 'awaiting_approval' AND r.context->>'_resume_step' <> a.step_id))""",
            (tenant_id or DEFAULT_TENANT, run_id, step_id),
        )
        row = cur.fetchone()
    return str(row[0]) if row else None


def list_decided_approvals(
    *, tenant_id: str = DEFAULT_TENANT, loaded_workflows: tuple[str, ...] | None = None
) -> list[ApprovalRequest]:
    """List settled decisions, or the current gates for an engine sweep.

    Apply the page limit after matching the waiting run and its current
    step. An unavailable definition may still be reported, but it cannot
    displace a decision this engine can act on.
    """
    settled = "status IN ('approved', 'rejected', 'expired')"
    if loaded_workflows is None:
        return _list(settled, "decided_at ASC", tenant_id)
    from robothor.db.connection import get_connection

    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT {_COLUMNS} FROM workflow_approvals AS a
                 WHERE a.tenant_id = %s AND {settled}
                   AND EXISTS (
                     SELECT 1 FROM workflow_runs AS r
                      WHERE r.id = a.run_id AND r.tenant_id = a.tenant_id
                        AND r.workflow_id = a.workflow_id
                        AND r.status = 'awaiting_approval'
                        AND r.context->>'_resume_step' = a.step_id
                        AND {_UNTOUCHED_DECIDED_GATE_SQL}
                   )
                 ORDER BY (a.workflow_id = ANY(%s::text[])) DESC, a.decided_at, a.id
                 LIMIT %s""",
            (tenant_id or DEFAULT_TENANT, list(loaded_workflows), _DRIVER_BATCH),
        )
        return [_row(r) for r in cur.fetchall()]


def _list(where: str, order: str, tenant_id: str) -> list[ApprovalRequest]:
    from robothor.db.connection import get_connection

    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            f"SELECT {_COLUMNS} FROM workflow_approvals "
            f"WHERE tenant_id = %s AND {where} ORDER BY {order} LIMIT {_DRIVER_BATCH}",
            (tenant_id or DEFAULT_TENANT,),
        )
        rows = cur.fetchall()
    return [_row(r) for r in rows]
