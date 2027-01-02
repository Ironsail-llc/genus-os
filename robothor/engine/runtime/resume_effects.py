"""Carry action receipts across native checkpoints without restoring old authority."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from robothor.engine.runtime.contracts import ExecutionContext


class ResumeReconciliationError(ValueError):
    """A resumed action has prior evidence that cannot be returned to this caller."""


def _lineage(saved: dict[str, Any], key: str, source: str, *current: str) -> tuple[str, ...]:
    earlier = saved.get(key, ())
    previous = saved.get(source)
    if not isinstance(earlier, (tuple, list)):
        raise ResumeReconciliationError("Reconcile the earlier run before resuming")
    sources = (previous,) if previous is not None else ()
    history = (*current, *sources, *earlier)
    if not all(isinstance(value, str) and value for value in history):
        raise ResumeReconciliationError("Reconcile the earlier run before resuming")
    return tuple(dict.fromkeys(history))


def continuation(
    context: ExecutionContext, previous: str, checkpoint: dict[str, Any]
) -> ExecutionContext:
    # The runtime wrote this metadata on the run, outside model messages and
    # checkpoint scratch data. Keep the new request, principal and limits.
    saved = checkpoint.get("runtime_context") or {}
    return replace(
        context,
        resumed_run_ids=_lineage(saved, "resumed_run_ids", "resume_from_run_id", previous),
        resumed_request_ids=_lineage(
            saved, "resumed_request_ids", "request_id", *context.resumed_request_ids
        ),
    )


def previous_receipt(
    cur: Any, context: ExecutionContext, run_id: str, agent_id: str, digest: str, refresh: bool
) -> dict[str, Any] | None:
    """Check an identical call in the resumed runs under the admission lock."""
    # A service and an operator can resume the same work under different
    # principal locks. Serialize only admission of an identical resumed
    # action. The subsequent statement sees the winning reservation before
    # either process can dispatch a duplicate. No lock spans a tool call.
    scope = json.dumps(["resume-effect", context.tenant_id, digest])
    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (scope,))

    # A delegated action has the old request ID but a distinct run. A
    # restarted parent cannot prove which sibling to credit. Reconcile it
    # without exposing its result or authorizing a second dispatch.
    # Hold a pending row through the ordinary fence below. A verifier can
    # otherwise settle it between this read and the in-flight check.
    direct = list(context.resumed_run_ids)
    requests = list(context.resumed_request_ids)
    # A second continuation can start from the same old checkpoint as the
    # first. Its sibling's work is visible only in the persisted run records.
    # Children in this new request also carry that history. A repeat by
    # the same owner here can use its own result, never an earlier child's.
    cur.execute(
        """SELECT id, state,
                  (run_id=ANY(%s) OR (request_id=%s AND request_id<>ALL(%s)))
                     AND principal_id=%s AND agent_id=%s
                     AND goal_id IS NOT DISTINCT FROM %s
                     AND budget_id IS NOT DISTINCT FROM %s AS same_owner
           FROM agent_runtime_effects e
           WHERE tenant_id=%s AND fingerprint=%s
             AND (run_id=ANY(%s) OR request_id=ANY(%s) OR (run_id<>%s AND EXISTS (
                 SELECT 1 FROM agent_runs r WHERE r.tenant_id=e.tenant_id AND r.id::text=e.run_id
                   AND (r.runtime_context->>'resume_from_run_id'=ANY(%s)
                        OR r.runtime_context->'resumed_request_ids' ?| %s))))
             AND (state IN ('confirmed', 'prepared', 'dispatching', 'uncertain')
                  OR (state='finished' AND (resolution->>'source'='operator'
                    OR (NOT %s AND resolution->>'source'='tool_response'))))
           ORDER BY created_at DESC LIMIT 1 FOR SHARE""",
        (
            direct,
            context.request_id,
            requests,
            context.principal_id,
            agent_id,
            context.goal_id,
            context.budget_id,
            context.tenant_id,
            digest,
            direct,
            requests,
            run_id,
            direct,
            requests,
            refresh,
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
           WHERE tenant_id=%s AND principal_id=%s AND agent_id=%s AND id=%s""",
        (context.tenant_id, context.principal_id, agent_id, prior["id"]),
    )
    row = cur.fetchone()
    return dict(row) if row else None
