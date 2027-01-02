"""Durable effect attempts, independent of worker memory and checkpoint versions.

The host must reserve before dispatch and finish only after a classified result.
Uncertainty is resolved by a trusted provider verifier, never by a model flag or
an absence observed while the provider may still complete the original request.
Arguments are fingerprinted, not copied into this store (they may hold secrets).
"""

from __future__ import annotations

import hashlib
import json
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol
from uuid import uuid4

from psycopg2.extras import Json, RealDictCursor

# Re-exported deliberately, with the `as` form mypy's no_implicit_reexport
# requires: every effect module reaches the database through THIS name, and
# the runtime tests patch it here as their single seam. Importing
# `robothor.db.connection.get_connection` directly in those modules type-checks
# and silently bypasses the patch — it broke 33 tests when I tried it.
from robothor.db.connection import get_connection as get_connection
from robothor.db.connection import tenant_scope

if TYPE_CHECKING:
    from collections.abc import Callable

    from robothor.engine.runtime.contracts import ExecutionContext


class EffectScope(Protocol):
    """What reading or resolving one record actually needs.

    `read` and `resolve` are also called from the recovery sweeps, which have
    no request and hand in a `SimpleNamespace` carrying just these two fields.
    Saying so makes that duck-typing checkable instead of a lie in the
    signature; `ExecutionContext` satisfies it structurally.
    """

    @property
    def tenant_id(self) -> str: ...

    @property
    def principal_id(self) -> str: ...


# Tools whose uncertain effects a host-owned verifier can read back and settle
# (task_recovery, note_recovery). Defined here, not in effect_recovery, because
# begin() needs it and effect_recovery imports this module.
# The four CRM writes keyed by an outside reference read back by that
# reference (crm_ref_recovery).
READBACK_TOOLS: frozenset[str] = frozenset(
    {
        "create_task",
        "create_note",
        "create_message",
        "create_conversation",
        "resolve_person_by_identifier",
        "resolve_company_by_identifier",
    }
)

# Tools the agent drives directly and whose result it can usually check itself:
# list the directory, read the file back, look at the page again. They are NOT
# confined to this host -- a shell command can run `curl -X POST` or `gh pr
# create`, and the browser can submit a form -- so exempting them is a trade-off,
# not a proof of safety: an uncertain call never fences a reworded call of the
# tool in a later request (its own request and identical arguments stay
# fenced), and a duplicate outside effect is accepted to keep the assistant's
# basic tools usable. Fencing them for the full window wedged an operator's
# shell for two weeks. Named here rather than taken from
# benchmark_sandbox.EXTERNAL_SIDE_EFFECT_TOOLS: that set is the benchmark's
# deny-list and deliberately includes exec and file writes.
HOST_LOCAL_TOOLS: frozenset[str] = frozenset({"exec", "execute_code", "browser", "write_file"})

# Work inside the engine, not a write to an outside system: starting
# sub-agents, handing an agent a skill's text (invoke_skill, kept out of
# the read-only table only so plan mode and the benchmark withhold it),
# saving an agent's standing instructions, which refuses a repeat by itself, and
# pausing or rescheduling a workflow, which a repeat leaves as it is. Never
# recorded as a fenced effect (effect_dispatch), so an engine stop inside the
# call, or two runs of one workflow (one principal) making it at once, cannot
# fence the principal's later calls. What a spawned agent sends outward is
# recorded under its own run, as any agent's is.
ENGINE_INTERNAL_TOOLS: frozenset[str] = frozenset(
    {
        "spawn_agent",
        "spawn_agents",
        "invoke_skill",
        "update_agent_instructions",
        "restore_agent_instructions",
        "pause_workflow",
        "resume_workflow",
        "reschedule_workflow",
        "edit_workflow",
        "restore_workflow",
        "create_chat_document",
    }
)

# Tools that report work rather than do it: escalate_case hands a case to the
# caller's escalation agent, send_notification writes a note to another
# agent's inbox. Another tool's unknown write in the same request or
# goal does not hold one back (begin(), fence 2); its own unknown calls still
# do. Core tools only, and a plugin cannot add one.
REPORTING_TOOLS: frozenset[str] = frozenset({"escalate_case", "send_notification"})


def is_report(tool_name: str, arguments: Any) -> bool:
    """Whether this call reports work rather than does it (begin(), fence 2).

    Besides REPORTING_TOOLS, a ``create_task`` that asks a person and names no
    agent: nothing starts on it, so it cannot route around a lost action, and a
    person must still hear of something urgent. A task for an agent starts that
    agent, which could repeat the lost write, so it waits like any write.
    """
    if tool_name in REPORTING_TOOLS:
        return True
    return (
        tool_name == "create_task"
        and isinstance(arguments, dict)
        and arguments.get("requiresHuman") is True
        and not arguments.get("assignedToAgent")
    )


# How long an uncertain effect from a tool with no verifier fences a reworded
# call of the same tool, on the same target, in a later request. Every other tool (mail, calendar,
# CRM writes, messages) cannot be read back, so a "send that again" after a
# timed-out send waits this long for reconciliation instead of sending twice.
# After it, effect_recovery.reconcile_unverifiable() releases the row as
# expired. One value for both, so the fence and the sweep cannot disagree.
UNCERTAIN_FENCE_WINDOW = "24 hours"

active_effect: ContextVar[dict[str, Any] | None] = ContextVar("active_effect", default=None)


#: The operator verb that records an unresolved effect's outcome.
RESOLVE_COMMAND = "genus effects resolve"


class EffectIdentityError(ValueError):
    """A native handler was handed arguments its admitted effect does not cover.

    Raised BEFORE the handler writes anything, so the refusal can state that
    nothing was applied: the effect settles as not applied instead of being
    left with an unknown outcome that fences the rest of the run.
    """

    def refusal(self) -> dict[str, Any]:
        """The tool result for this refusal."""
        return {
            "error": str(self),
            "applied": False,
            "outcome_unknown": False,
            "retryable": False,
        }


class EffectPendingError(ValueError):
    """A write refused BEFORE dispatch because an earlier one is unresolved.

    Nothing was sent. ``same_action`` says whether the refused call is the very
    call whose outcome is unknown (so it may already have taken effect) or a
    different call on the same target. The message names the earlier action and
    how it is cleared, so neither the model nor a person reads the refusal as
    "may have been delivered".
    """

    not_sent = True

    def __init__(
        self,
        effect_id: Any,
        *,
        record: dict[str, Any] | None = None,
        same_action: bool = False,
        verifiable: bool = False,
    ) -> None:
        self.effect_id = str(effect_id)
        self.record = dict(record or {})
        self.same_action = same_action
        self.tool = str(self.record.get("tool_name") or "")
        self.target = dict(self.record.get("target") or {})
        when = self.record.get("created_at")
        self.at = (
            when.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
            if isinstance(when, datetime)
            else ""
        )
        super().__init__(self._message(verifiable))

    def _message(self, verifiable: bool) -> str:
        tool = self.tool or "write"
        from robothor.engine.runtime.effect_tools import short

        on = ", ".join(f"{key}={short(value)}" for key, value in self.target.items())
        earlier = f"the earlier {tool} call" + (f" to {on}" if on else "")
        if self.at:
            earlier += f" at {self.at}"
        if self.same_action:
            head = (
                f"This call was NOT sent again: it repeats {earlier}, whose outcome is "
                f"unknown (effect {self.effect_id}) and which may already have taken effect."
            )
        else:
            head = (
                f"This write was NOT sent: {earlier} has an unknown outcome "
                f"(effect {self.effect_id}), and sending now could act on it twice."
            )
        resolve = (
            f"an operator can record its outcome with `{RESOLVE_COMMAND} {self.effect_id} "
            '--outcome applied|not-applied --reason "..."`'
        )
        if self.record.get("goal_id"):
            clear = "Its goal's reconciliation settles it."
        elif verifiable:
            clear = f"A read-back of that call clears it when it can tell; {resolve}."
        else:
            clear = f"It is released 24 hours after that call, or {resolve}."
        return f"{head} {clear}"

    def blocked_by(self) -> dict[str, Any]:
        """What the refusal names, for a tool result."""
        return {
            "effect_id": self.effect_id,
            "tool": self.tool,
            "target": self.target,
            "at": self.at,
        }


@dataclass(frozen=True)
class Verification:
    outcome: str
    settled: bool = False
    reference: str = ""
    result: dict[str, Any] | None = None


def _stored(result: Any) -> Any:
    """A provider's result as an effects row may keep it: redacted."""
    from robothor.secrets.redaction import redact_tool_result

    return redact_tool_result(result)


#: Tools whose identical call does new work each time, because what it acts on
#: is read when it runs: ``git_push`` pushes whatever HEAD is then, and an agent
#: calls it with the same (usually empty) arguments after every commit. Replaying
#: the first push's result would report a later commit as pushed, so its
#: result is never stored as a receipt (effect_results.cacheable) and a
#: receipt an older release stored is never looked up (begin).
NEVER_REPLAYED_TOOLS = frozenset({"git_push"})


#: Whether a row's target holds a new call: the whole tool, a row with no key or
#: of the other kind, the same target, the same event, or the same call for a
#: record as another event made (``effect_tools.event_key`` has the last two apart).
_SAME_TARGET = """(%s OR target_key IS NULL OR target_key=%s
                       OR starts_with(target_key,'event:')<>%s
                       OR split_part(target_key,':',2)=NULLIF(split_part(%s,':',2),'')
                       OR split_part(target_key,':',3)=NULLIF(split_part(%s,':',3),''))"""


def fingerprint(tool_name: str, arguments: Any) -> str:
    if tool_name == "create_task" and isinstance(arguments, dict):
        # Presentation does not change the business action or its retry identity.
        arguments = {key: value for key, value in arguments.items() if key != "finalReport"}
    payload = json.dumps(
        [tool_name, arguments], sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _lock(cur: Any, context: ExecutionContext) -> None:
    if context.goal_id:
        # Serialize admission against family completion/reconciliation checks.
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("goals:" + context.tenant_id,))
    scope = json.dumps([context.tenant_id, context.principal_id]).encode()
    key = int.from_bytes(hashlib.sha256(scope).digest()[:8], "big", signed=True)
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (key,))


def _refresh_on_resume(tool: str, args: Any) -> bool:
    """A prior host response cannot describe this run's workspace or browser session."""
    if tool == "browser":
        # Interactions, evaluation and durable browser workflows can submit writes.
        return isinstance(args, dict) and args.get("action") in (
            "start",
            "stop",
            "navigate",
            "status",
            "screenshot",
            "snapshot",
            "tabs",
            "pdf",
            "console",
        )
    return tool in HOST_LOCAL_TOOLS


def begin(
    context: ExecutionContext,
    run_id: str,
    agent_id: str,
    tool_name: str,
    arguments: Any,
    *,
    standing_pass: bool = False,
    event: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Reserve one dispatch or return an already reconciled result for this request.

    ``standing_pass``: a scheduled pass that finds its own work
    (``effect_tools.is_standing_pass``). An earlier tick whose outcome is
    unknown does not hold it, and is closed as ``superseded``; a live one, and
    its own request's, still hold it.

    ``event``: the event a workflow step makes this call for, and what the call
    says apart from naming that event ("" when it names no record). A plugin tool that
    declares nothing about its writes is then fenced per event instead of as a
    whole (``effect_tools.event_key``).
    """
    from robothor.engine.runtime import effect_tools

    digest = fingerprint(tool_name, arguments)
    target = effect_tools.target_of(tool_name, arguments)
    per_event = effect_tools.event_key(tool_name, event)
    by_event = per_event is not None
    key = per_event or effect_tools.target_key(tool_name, target)
    whole_tool = not by_event and effect_tools.fences_whole_tool(tool_name)
    same_target = (whole_tool, key, by_event, key, key)
    refresh = effect_tools.refreshes(tool_name, arguments)
    with (
        tenant_scope(context.tenant_id),
        get_connection() as conn,
        conn.cursor(cursor_factory=RealDictCursor) as cur,
    ):
        _lock(cur, context)
        if tool_name not in NEVER_REPLAYED_TOOLS:
            if context.resumed_run_ids or context.resumed_request_ids:
                from robothor.engine.runtime.resume_effects import previous_receipt

                # Only a reported response gets refreshed. Verified results,
                # operator decisions and pending actions keep their normal guards.
                previous = previous_receipt(
                    cur,
                    context,
                    run_id,
                    agent_id,
                    digest,
                    refresh or _refresh_on_resume(tool_name, arguments),
                )
                if previous is not None:
                    return previous
            cur.execute(
                """SELECT * FROM agent_runtime_effects WHERE tenant_id=%s AND principal_id=%s
                   AND request_id=%s AND fingerprint=%s AND (state='confirmed'
                     OR (state='finished' AND (resolution->>'source'='operator'
                       OR (NOT %s AND resolution->>'source'='tool_response'))))
                   ORDER BY created_at DESC LIMIT 1""",
                (context.tenant_id, context.principal_id, context.request_id, digest, refresh),
            )
            confirmed = cur.fetchone()
            if confirmed:
                return dict(confirmed)
        # Three fences, each with its reason:
        # 1. the identical call (same tool and arguments) while unresolved, in
        #    any request, for as long as it is unresolved: never send twice;
        # 2. any uncertain write in this request, goal or goal family: a goal's
        #    family is reconciled by the goal machinery, and within one request
        #    the agent must not route around an action it just lost track of.
        #    A report (is_report) is held here only by its OWN tool's
        #    uncertain rows on the same target (the whole tool when it declares
        #    none), in every scope: reporting another tool's unknown write is
        #    not that write, but a reworded repeat of the report is;
        # 3. across requests, the same tool on the same TARGET (what the write
        #    acts on; effect_tools.target_of), however it is worded: a reworded
        #    "send that again" must wait. Unbounded for tools a verifier settles,
        #    never for host-local tools, else only while the uncertain row is
        #    younger than UNCERTAIN_FENCE_WINDOW. Only a target its plugin
        #    declares narrows this (effect_tools.fences_whole_tool): a target
        #    guessed from the arguments could let a retry with one more optional
        #    argument through. Every other tool, and any row with no target_key
        #    (recorded before targets were, or for a tool with no declared
        #    target), fences the whole tool, as all of them did before.
        #    A workflow step's call for an event is keyed by that event instead
        #    (effect_tools.event_key): another event is other work, and one
        #    interrupted run must not hold every later event for a day. Keys of
        #    the two kinds say nothing about each other, so a row of the other
        #    kind (the plugin changed what it declares) holds as an unkeyed one.
        # A row of a verified tool that its read-back cannot look up (see
        # effect_tools.READBACK_NEEDS) keeps the window like any unverifiable one.
        unreadable, unreadable_params = effect_tools.unreadable_rows_sql()
        cur.execute(
            f"""SELECT id,tool_name,target,fingerprint,goal_id,created_at,state,request_id
               FROM agent_runtime_effects WHERE tenant_id=%s AND principal_id=%s
               AND (NOT %s OR state<>'uncertain' OR request_id=%s)
               AND (state IN ('prepared','dispatching','uncertain') AND fingerprint=%s
                 OR state='uncertain' AND (((request_id=%s OR goal_id=%s OR budget_id=%s)
                     AND (NOT %s OR (tool_name=%s AND {_SAME_TARGET})))
                   OR (goal_id IS NULL AND budget_id IS NULL AND tool_name=%s AND NOT %s
                       AND {_SAME_TARGET}
                       AND ((%s AND NOT {unreadable})
                            OR updated_at > now() - %s::interval))))
               ORDER BY created_at LIMIT 1""",  # noqa: S608 - constant SQL fragment
            (
                context.tenant_id,
                context.principal_id,
                standing_pass,
                context.request_id,
                digest,
                context.request_id,
                context.goal_id,
                context.budget_id,
                is_report(tool_name, arguments),
                tool_name,
                *same_target,
                tool_name,
                tool_name in HOST_LOCAL_TOOLS,
                *same_target,
                effect_tools.has_verifier(tool_name),
                *unreadable_params,
                UNCERTAIN_FENCE_WINDOW,
            ),
        )
        pending = cur.fetchone()
        if pending:
            raise EffectPendingError(
                pending["id"],
                record=dict(pending),
                same_action=pending["fingerprint"] == digest,
                verifiable=effect_tools.has_verifier(pending["tool_name"]),
            )
        if standing_pass:
            # One unresolved row per identical call (a unique index): this tick
            # takes over from the interrupted one, whose row keeps saying so.
            cur.execute(
                """UPDATE agent_runtime_effects SET state='finished',resolution=%s,
                   version=version+1,updated_at=now()
                   WHERE tenant_id=%s AND principal_id=%s AND fingerprint=%s
                     AND goal_id IS NULL AND state='uncertain'""",
                (
                    Json(
                        {
                            "source": "superseded",
                            "verified": False,
                            "actor": "system:scheduled-pass",
                            "note": f"outcome unknown; the next scheduled pass, run {run_id}, "
                            "took over the waiting work",
                        }
                    ),
                    context.tenant_id,
                    context.principal_id,
                    digest,
                ),
            )
        identifier = str(uuid4())
        cur.execute(
            """INSERT INTO agent_runtime_effects
               (id,tenant_id,principal_id,request_id,run_id,agent_id,goal_id,budget_id,
                tool_name,fingerprint,target,target_key,state)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'prepared')
               RETURNING *""",
            (
                identifier,
                context.tenant_id,
                context.principal_id,
                context.request_id,
                run_id,
                agent_id,
                context.goal_id,
                context.budget_id,
                tool_name,
                digest,
                Json(effect_tools.stored(tool_name, target)),
                key,
            ),
        )
        return dict(cur.fetchone())


def mark_dispatched(context: ExecutionContext, effect_id: Any, run_id: str) -> bool:
    """Only the owner of a still-prepared record may cross the dispatch boundary."""
    with tenant_scope(context.tenant_id), get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE agent_runtime_effects SET state='dispatching',version=version+1,updated_at=now()
               WHERE id=%s AND tenant_id=%s AND principal_id=%s AND request_id=%s
                 AND run_id=%s AND state='prepared'""",
            (effect_id, context.tenant_id, context.principal_id, context.request_id, run_id),
        )
        return bool(cur.rowcount == 1)


def finish(context: ExecutionContext, effect_id: Any, run_id: str, *, uncertain: bool) -> bool:
    """A late worker cannot overwrite a recovery verdict or another worker's record."""
    with tenant_scope(context.tenant_id), get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE agent_runtime_effects SET state=%s,version=version+1,updated_at=now()
               WHERE id=%s AND tenant_id=%s AND principal_id=%s AND request_id=%s
                 AND run_id=%s AND state IN ('prepared','dispatching')""",
            (
                "uncertain" if uncertain else "finished",
                effect_id,
                context.tenant_id,
                context.principal_id,
                context.request_id,
                run_id,
            ),
        )
        return bool(cur.rowcount == 1)


def abandon_run(context: ExecutionContext, run_id: str) -> int:
    """The host observed worker loss: surviving dispatch intents now require readback."""
    with tenant_scope(context.tenant_id), get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE agent_runtime_effects SET state=CASE WHEN state='prepared' THEN 'not_applied' ELSE 'uncertain' END,
               version=version+1,updated_at=now()
               WHERE tenant_id=%s AND principal_id=%s AND run_id=%s AND state IN ('prepared','dispatching')""",
            (context.tenant_id, context.principal_id, run_id),
        )
        return int(cur.rowcount)


def read(context: EffectScope, effect_id: Any) -> dict[str, Any] | None:
    with (
        tenant_scope(context.tenant_id),
        get_connection() as conn,
        conn.cursor(cursor_factory=RealDictCursor) as cur,
    ):
        cur.execute(
            "SELECT * FROM agent_runtime_effects WHERE id=%s AND tenant_id=%s AND principal_id=%s",
            (effect_id, context.tenant_id, context.principal_id),
        )
        row = cur.fetchone()
        return dict(row) if row else None


def resolve(
    context: EffectScope, effect_id: Any, verifier: Callable[[dict[str, Any]], Verification]
) -> bool:
    """Invoke a host-owned provider verifier outside the database transaction.

    A not-applied verdict must be definitive: an eventually consistent missing
    resource, or an in-flight request, does not establish that no effect can occur.
    This is a host extension interface, not a tool or model-supplied callback.
    For a host-keyed create, ``robothor.db.effect_writes`` is what makes a
    missing row definitive.
    """
    record = read(context, effect_id)
    if not record or record["state"] != "uncertain":
        return False
    verdict = verifier(record)
    if not isinstance(verdict, Verification) or verdict.outcome not in {
        "applied",
        "not_applied",
        "unknown",
    }:
        raise ValueError("invalid provider verification")
    if verdict.outcome == "unknown" or verdict.settled is not True:
        return False
    if not verdict.reference or not isinstance(verdict.reference, str):
        raise ValueError("provider evidence reference required")
    if verdict.outcome == "applied" and (
        not isinstance(verdict.result, dict) or verdict.result.get("error")
    ):
        raise ValueError("verified result required")
    with tenant_scope(context.tenant_id), get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE agent_runtime_effects SET state=%s,resolution=%s,version=version+1,updated_at=now()
               WHERE id=%s AND tenant_id=%s AND principal_id=%s AND version=%s AND state='uncertain'""",
            (
                "confirmed" if verdict.outcome == "applied" else "not_applied",
                Json({"reference": verdict.reference, "result": _stored(verdict.result)}),
                effect_id,
                context.tenant_id,
                context.principal_id,
                record["version"],
            ),
        )
        return bool(cur.rowcount == 1)


def attest(context: EffectScope, effect_id: Any, *, actor: str, note: str) -> bool:
    """Record an authorized reconciliation without manufacturing provider evidence.

    Callers must establish operator authority. Active dispatches cannot be
    attested: their workers must first stop and leave an uncertain receipt.
    """
    return _release(context, effect_id, source="reconciled", actor=actor, note=note)


def expire(context: EffectScope, effect_id: Any, *, actor: str, note: str) -> bool:
    """Release a goal-less uncertain effect whose fence window lapsed unverified.

    The system's housekeeping, not an operator decision: recorded with source
    ``expired`` so no receipt can present it as a human reconciliation.
    """
    return _release(context, effect_id, source="expired", actor=actor, note=note)


def _release(context: EffectScope, effect_id: Any, *, source: str, actor: str, note: str) -> bool:
    if not actor.strip() or not note.strip():
        raise ValueError("reconciliation requires an actor and an audit note")
    with tenant_scope(context.tenant_id), get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE agent_runtime_effects SET state='finished', resolution=%s,
               version=version+1,updated_at=now()
               WHERE id=%s AND tenant_id=%s AND principal_id=%s AND goal_id IS NULL AND state='uncertain'""",
            (
                Json({"source": source, "verified": False, "actor": actor, "note": note}),
                effect_id,
                context.tenant_id,
                context.principal_id,
            ),
        )
        return bool(cur.rowcount == 1)


def unresolved(tenant_id: str, limit: int = 100) -> list[dict[str, Any]]:
    """One tenant's unresolved effects, oldest first, for an operator. Reads only."""
    with (
        tenant_scope(tenant_id),
        get_connection() as conn,
        conn.cursor(cursor_factory=RealDictCursor) as cur,
    ):
        cur.execute(
            """SELECT id,principal_id,request_id,goal_id,tool_name,target,state,
                      created_at,updated_at
               FROM agent_runtime_effects
               WHERE tenant_id=%s AND state IN ('prepared','dispatching','uncertain')
               ORDER BY created_at,id LIMIT %s""",
            (tenant_id, max(1, min(int(limit), 1000))),
        )
        return [dict(row) for row in cur.fetchall()]


OPERATOR_OUTCOMES = frozenset({"applied", "not_applied"})


def operator_resolve(
    tenant_id: str, effect_id: Any, *, outcome: str, actor: str, reason: str
) -> bool:
    """Record an operator's finding about an uncertain effect, with the reason.

    ``applied``: the operator saw it take effect; the row is finished, and the
    identical call in its own request is answered from it, never sent again.
    ``not_applied``: the operator established it did not; a new attempt may go.
    Neither is provider evidence (``verified`` stays false). Only an uncertain,
    goal-less effect of this tenant can be resolved this way: an in-flight
    dispatch must stop first, and a goal's family is the goal's to reconcile.
    """
    if outcome not in OPERATOR_OUTCOMES:
        raise ValueError("outcome must be 'applied' or 'not_applied'")
    if not str(actor).strip() or not str(reason).strip():
        raise ValueError("an operator resolution requires an actor and a reason")
    resolution = {
        "source": "operator",
        "outcome": outcome,
        "verified": False,
        "actor": actor,
        "note": reason,
        "result": {"outcome": outcome, "resolved_by": "operator", "note": reason},
    }
    with tenant_scope(tenant_id), get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE agent_runtime_effects SET state=%s,resolution=%s,
               version=version+1,updated_at=now()
               WHERE id=%s AND tenant_id=%s AND goal_id IS NULL AND state='uncertain'""",
            (
                "finished" if outcome == "applied" else "not_applied",
                Json(resolution),
                str(effect_id),
                tenant_id,
            ),
        )
        return bool(cur.rowcount == 1)
