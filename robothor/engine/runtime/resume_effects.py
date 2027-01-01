"""Carry action receipts across native checkpoints without restoring old authority."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from robothor.engine.runtime.contracts import ExecutionContext


class ResumeReconciliationError(ValueError):
    """A resumed action has prior evidence that cannot be returned to this caller."""


def continuation(
    context: ExecutionContext, previous: str, checkpoint: dict[str, Any]
) -> ExecutionContext:
    # The runtime wrote this metadata on the run, outside model messages and
    # checkpoint scratch data. Keep the new request, principal and limits.
    saved = checkpoint.get("runtime_context") or {}
    earlier = saved.get("resumed_run_ids", ())
    if not isinstance(earlier, (tuple, list)) or not all(
        isinstance(key, str) and key for key in earlier
    ):
        raise ResumeReconciliationError("Reconcile the earlier run before resuming")
    parent = saved.get("resume_from_run_id")
    if parent is not None and (not isinstance(parent, str) or not parent):
        raise ResumeReconciliationError("Reconcile the earlier run before resuming")
    history = (previous, parent, *earlier) if parent else (previous, *earlier)
    return replace(context, resumed_run_ids=tuple(dict.fromkeys(history)))


def previous_receipt(
    cur: Any, context: ExecutionContext, agent_id: str, digest: str, refresh: bool
) -> dict[str, Any] | None:
    """Check an identical call in the resumed runs under the admission lock."""
    cur.execute(
        """SELECT id, state,
                  principal_id=%s AND agent_id=%s AND goal_id IS NOT DISTINCT FROM %s
                     AND budget_id IS NOT DISTINCT FROM %s AS same_owner
           FROM agent_runtime_effects
           WHERE tenant_id=%s AND run_id=ANY(%s) AND fingerprint=%s
             AND state IN ('confirmed', 'prepared', 'dispatching', 'uncertain', 'finished')
           ORDER BY created_at DESC LIMIT 1""",
        (
            context.principal_id,
            agent_id,
            context.goal_id,
            context.budget_id,
            context.tenant_id,
            list(context.resumed_run_ids),
            digest,
        ),
    )
    prior = cur.fetchone()
    if not prior:
        return None
    if not prior["same_owner"]:
        raise ResumeReconciliationError("Reconcile the earlier action before continuing")
    if prior["state"] not in ("confirmed", "finished"):
        # Pending calls still go through the ordinary uncertainty fence.
        return None
    cur.execute(
        """SELECT * FROM agent_runtime_effects
           WHERE tenant_id=%s AND principal_id=%s AND agent_id=%s AND id=%s
             AND (state='confirmed' OR (state='finished' AND
                 (resolution->>'source'='operator'
                    OR (NOT %s AND resolution->>'source'='tool_response'))))""",
        (context.tenant_id, context.principal_id, agent_id, prior["id"], refresh),
    )
    row = cur.fetchone()
    return dict(row) if row else None
