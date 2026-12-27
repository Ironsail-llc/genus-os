"""Where an interrupted workflow run is found, claimed and handed back to the engine.

A hook or cron workflow run records an owner (the engine process running it)
and a resume count in its persisted context (:data:`RESUME_KEY`), and its whole
context, completed steps' outputs included, after every step. A run left
``running`` whose owner is gone (a stop, a crash) is *interrupted*: an engine
claims it here, as the same run, and continues it from the first step that had
not completed (``WorkflowEngine.resume_interrupted``).

Owner liveness is a Postgres session advisory lock each engine holds on a
connection of its own for as long as the process lives (:meth:`ResumeStore.hold`):
the lock goes when the process does, gracefully or not. A free lock alone is
not proof, though: a live engine loses it for a while when its connection
drops. So each run also carries a lease (``beat`` in :data:`RESUME_KEY`, the
database's clock), renewed by its owner at every step and every scan, and
another engine takes a run over only once its owner's lock is free and its
lease has lapsed (:data:`LEASE_STALE_SECONDS`). A run written before leases
existed is taken on a free lock, as before; an engine stopping gracefully
drops its runs' leases, so a restart resumes them at once. The claim is one
transaction over the run's row, so two engines (the start-up scan and the
hook backlog, or two replicas) never both resume a run.

Every function here is synchronous; the engine calls them through
``asyncio.to_thread``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from robothor.engine.models import RunStatus, WorkflowRun

if TYPE_CHECKING:
    from collections.abc import Callable

    from psycopg2.extensions import connection

logger = logging.getLogger(__name__)

#: Context key of a run that resumes after an interruption: ``{"owner", "count"}``.
RESUME_KEY = "_resume"

#: Context key naming the next step to run; "" when nothing is left to run.
CURSOR_KEY = "_resume_cursor"

#: Context key with the run's step results so far: ``[[step_id, type, status], ...]``.
RESULTS_KEY = "_resume_results"

#: Context key of the parallel step in flight: ``{"step", "mark", "done": [...]}``.
PARALLEL_KEY = "_resume_parallel"

#: Triggers whose runs resume. A manual or agent-started run has a caller
#: waiting on it, gone after a restart; it is closed as cancelled instead.
RESUMABLE_TRIGGERS = frozenset({"hook", "cron"})

#: Under HA, how long another engine's liveness lock must stay free before its
#: runs are claimed. A live engine can lose the lock for a moment (a database
#: restart, a dropped connection) and takes it back on its next scan, every
#: 60 s; a free lock alone is not proof that it died.
OWNER_GRACE_SECONDS = 120

#: How often a live engine scans (the watchdog's resume tick) and so renews
#: the lease on each of its runs.
SCAN_SECONDS = 60

#: How old a run's lease must be before another engine may take the run over:
#: several missed scans, so a slow tick or a database blip is not a death.
LEASE_STALE_SECONDS = 3 * SCAN_SECONDS

#: SQL for a run context written by its owner (one ``%s``, the context JSON),
#: with its lease renewed on the database's clock. A context with no
#: :data:`RESUME_KEY` is written unchanged.
LEASED_CONTEXT_SQL = (
    "jsonb_set(%s::jsonb, '{_resume,beat}', to_jsonb(EXTRACT(EPOCH FROM now())::float8))"
)


class RunTakenOver(Exception):  # noqa: N818 - a state, not an error
    """This engine's run was claimed by another engine: it must not go on."""


#: The error on a step row that was in flight when its run was interrupted.
INTERRUPTED_STEP_MESSAGE = (
    "Interrupted: the engine stopped while this step ran; it runs again from its start "
    "when the run resumes"
)


#: How the error message of an agent run a workflow resume superseded begins.
SUPERSEDED_PREFIX = "Cancelled: superseded by workflow resume of run "


def superseded_by_workflow_resume(error_message: str | None) -> bool:
    """Whether an agent run (or one it spawned) was cancelled because its workflow
    step runs again: the agent resume must not run it as well."""
    return (error_message or "").startswith(SUPERSEDED_PREFIX)


def fleet_run(trigger_detail: str) -> bool:
    """A managed fleet schedule's run: admitted by its release and generation, so
    only its schedule may start it; a resume would run it unadmitted."""
    return (trigger_detail or "").startswith("fleet:")


class OwnerWatch:
    """When a free liveness lock means a dead owner.

    With no grace (one engine per tenant), at once. With a grace (HA), only
    once the lock has been seen free, every time it was looked at, for that long.
    """

    def __init__(self, grace_seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.grace_seconds = grace_seconds
        self._clock = clock
        self._free_since: dict[str, float] = {}
        # Claims probe from worker threads (asyncio.to_thread), several at once.
        self._lock = threading.Lock()

    def dead(self, owner: str, *, lock_free: bool) -> bool:
        with self._lock:
            if not lock_free:
                self._free_since.pop(owner, None)
                return False
            now = self._clock()
            first = self._free_since.setdefault(owner, now)
            return now - first >= self.grace_seconds


def new_owner() -> str:
    """A token naming this engine process, unique across restarts and hosts."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:12]}"


def _lock_key(tenant_id: str, owner: str) -> str:
    return json.dumps(["workflow-owner", tenant_id, owner])


@dataclass
class ResumeClaim:
    """What claiming an interrupted run found.

    ``outcome``: ``claimed`` (the run is this engine's to continue, its resume
    charged), ``live`` (another engine, or this one, still runs it),
    ``finished`` (no longer running), ``unknown`` (no such run, or one started
    before runs recorded an owner).
    """

    outcome: str
    run: WorkflowRun | None = None
    #: Steps that were in flight: (step id, step type). Their rows are closed.
    in_flight: list[tuple[str, str]] = field(default_factory=list)
    #: Times the run has now been resumed, this one included.
    resumes: int = 0


class ResumeStore:
    """The database side of resuming interrupted runs, for one tenant."""

    def __init__(self, tenant_id: str) -> None:
        self.tenant_id = tenant_id
        self._held: connection | None = None
        self._owner = ""
        # hold() runs in a worker thread (the scan) and on the loop (a run
        # start, ensure_held): one at a time, so only one session is opened.
        self._holding = threading.Lock()
        from robothor.engine.leader import ha_leader_enabled

        self._watch = OwnerWatch(OWNER_GRACE_SECONDS if ha_leader_enabled() else 0)

    def hold(self, owner: str) -> None:
        """Hold ``owner``'s liveness lock for as long as this process lives.

        Called again on every scan: a connection the database dropped is
        replaced and the lock taken again. The owner token is unique to this
        process, so the lock is taken with the non-blocking form: refused, it
        is simply not held.
        """
        with self._holding:
            self._hold(owner)

    def _hold(self, owner: str) -> None:
        if self._held is not None and self._owner == owner:
            try:
                with self._held.cursor() as cur:
                    cur.execute("SELECT 1")
                return
            except Exception:  # noqa: BLE001 - a dead connection is replaced below
                self.release()
        import psycopg2

        from robothor.db.connection import get_connection

        try:
            with get_connection() as source:
                # ``dsn`` masks the password; the connection's own is passed on.
                dsn, password = source.dsn, source.info.password
            conn = psycopg2.connect(dsn, password=password, connect_timeout=5)
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
                    (_lock_key(self.tenant_id, owner),),
                )
                taken = bool(cur.fetchone()[0])
            if not taken:
                conn.close()
                logger.warning("Workflow owner lock unavailable: held by another session")
                return
            self._held, self._owner = conn, owner
        except Exception as e:  # noqa: BLE001 - runs still execute; only HA resume needs it
            logger.warning("Workflow owner lock unavailable: %s", e)

    def ensure_held(self, owner: str) -> bool:
        """Take ``owner``'s liveness lock if not held yet; whether it is held.

        Before a run is recorded as resumable: a process that never scans (a
        CLI run) would otherwise look dead to the daemon's scan and lose its run.
        """
        with self._holding:
            if self._held is None or self._owner != owner:
                self._hold(owner)
            return self._held is not None and self._owner == owner

    def release(self) -> None:
        if self._held is not None:
            with contextlib.suppress(Exception):  # closing is all that is left to do
                self._held.close()
        self._held = None

    def beat(self, owner: str, run_ids: list[str]) -> list[str]:
        """Renew ``owner``'s lease on its runs among ``run_ids``; the ones another owner took.

        Called at every scan, before anything is claimed. A run with no row
        (its start write was lost) or no owner is neither.
        """
        if not run_ids:
            return []
        from robothor.db.connection import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE workflow_runs SET context = jsonb_set(context, '{_resume,beat}', "
                "to_jsonb(EXTRACT(EPOCH FROM now())::float8)) "
                "WHERE tenant_id = %s AND id::text = ANY(%s) "
                "AND status IN ('running', 'pending') AND context->'_resume'->>'owner' = %s",
                (self.tenant_id, list(run_ids), owner),
            )
            cur.execute(
                "SELECT id::text FROM workflow_runs WHERE tenant_id = %s AND id::text = ANY(%s) "
                "AND COALESCE(context->'_resume'->>'owner', '') NOT IN ('', %s)",
                (self.tenant_id, list(run_ids), owner),
            )
            others = [str(r[0]) for r in cur.fetchall()]
            conn.commit()
        return others

    def expire(self, owner: str) -> None:
        """Drop the lease of ``owner``'s unfinished runs: it is stopping, gracefully.

        Its lock goes with the process, so the next start (or a live replica)
        takes them at once instead of waiting for the lease to lapse.
        """
        from robothor.db.connection import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE workflow_runs SET context = context #- '{_resume,beat}' "
                "WHERE tenant_id = %s AND status IN ('running', 'pending') "
                "AND context->'_resume'->>'owner' = %s",
                (self.tenant_id, owner),
            )
            conn.commit()

    def interrupted(self) -> list[tuple[str, str]]:
        """Runs of this tenant left ``running`` that record an owner: (run id, owner)."""
        from robothor.db.connection import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT id::text, COALESCE(context->%s->>'owner', '') FROM workflow_runs "
                "WHERE tenant_id = %s AND status = 'running' AND context ? %s "
                "ORDER BY started_at",
                (RESUME_KEY, self.tenant_id, RESUME_KEY),
            )
            return [(str(r[0]), str(r[1])) for r in cur.fetchall()]

    def _owner_alive(self, cur: Any, owner: str) -> bool:
        """Whether ``owner`` may still be running. Probing its lock takes and drops it.

        Shared: the owner's own hold is exclusive, and two probes at once (parallel
        resumes of one dead owner's runs) must not see each other as the owner.
        """
        key = _lock_key(self.tenant_id, owner)
        cur.execute("SELECT pg_try_advisory_lock_shared(hashtextextended(%s, 0))", (key,))
        free = bool(cur.fetchone()[0])
        if free:
            cur.execute("SELECT pg_advisory_unlock_shared(hashtextextended(%s, 0))", (key,))
        return not self._watch.dead(owner, lock_free=free)

    def claim(self, run_id: str, owner: str) -> ResumeClaim:
        """Take an interrupted run for ``owner``, charging one resume.

        A run ``owner`` itself holds is never claimed: a live engine does not
        resume its own runs (it may be stopping; it may have lost only a
        write). A run another owner holds is claimed only once that owner is gone:
        its lock free (:class:`OwnerWatch`) and its lease, if the run has one,
        lapsed. The steps left ``running`` are closed in the same transaction.
        """
        from robothor.db.connection import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT workflow_id, tenant_id, trigger_type, trigger_detail, correlation_id, "
                "status, context, started_at, EXTRACT(EPOCH FROM now())::float8 "
                "FROM workflow_runs "
                "WHERE id = %s AND tenant_id = %s FOR UPDATE",
                (run_id, self.tenant_id),
            )
            row = cur.fetchone()
            context = (
                (row[6] if isinstance(row[6], dict) else json.loads(row[6] or "{}")) if row else {}
            )
            marker = context.get(RESUME_KEY) if isinstance(context, dict) else None
            if row is None or not isinstance(marker, dict):
                conn.rollback()
                return ResumeClaim(outcome="unknown")
            if row[5] not in (RunStatus.RUNNING.value, RunStatus.PENDING.value):
                conn.rollback()
                return ResumeClaim(outcome="finished")
            held_by = str(marker.get("owner") or "")
            now = float(row[8])
            beat = marker.get("beat")
            leased = isinstance(beat, (int, float)) and now - beat < LEASE_STALE_SECONDS
            if held_by == owner or (held_by and (self._owner_alive(cur, held_by) or leased)):
                conn.rollback()
                return ResumeClaim(outcome="live")

            resumes = int(marker.get("count") or 0) + 1
            context[RESUME_KEY] = {**marker, "owner": owner, "count": resumes, "beat": now}
            cur.execute(
                "UPDATE workflow_runs SET status = 'running', context = %s WHERE id = %s",
                (json.dumps(context, default=str), run_id),
            )
            cur.execute(
                "UPDATE workflow_run_steps SET status = 'failed', error_message = %s, "
                "completed_at = NOW() WHERE run_id = %s AND status = 'running' "
                "RETURNING step_id, step_type",
                (INTERRUPTED_STEP_MESSAGE, run_id),
            )
            in_flight = [(str(s[0]), str(s[1])) for s in cur.fetchall()]
            conn.commit()

        run = WorkflowRun(
            id=run_id,
            workflow_id=row[0],
            tenant_id=row[1],
            trigger_type=row[2] or "",
            trigger_detail=row[3] or "",
            correlation_id=row[4],
            status=RunStatus.RUNNING,
            started_at=row[7],
            context=context,
        )
        return ResumeClaim(outcome="claimed", run=run, in_flight=in_flight, resumes=resumes)

    def supersede_agent_runs(self, run: WorkflowRun, step_ids: list[str], reason: str) -> int:
        """Cancel the agent runs of ``step_ids`` the interruption left behind.

        Those steps run again as new agent runs; the interrupted ones, and the
        agent runs they spawned, are cancelled with ``reason`` and never resumed
        on their own (the agent resume skips a workflow's agent runs, and any run
        cancelled with a :data:`SUPERSEDED_PREFIX` reason).
        """
        if not step_ids:
            return 0
        from robothor.db.connection import get_connection

        details = [f"workflow:{run.workflow_id}:{s}" for s in step_ids]
        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE agent_runs SET status = 'cancelled', error_message = %s, "
                "completed_at = COALESCE(completed_at, NOW()) "
                "WHERE tenant_id = %s AND trigger_type = 'workflow' "
                "AND trigger_detail = ANY(%s) AND correlation_id::text = %s "
                "AND status IN ('pending', 'running', 'cancelled') "
                "AND COALESCE(error_message, '') <> %s RETURNING id::text",
                (
                    reason,
                    run.tenant_id,
                    details,
                    str(run.correlation_id or run.id),
                    reason,
                ),
            )
            superseded = [str(r[0]) for r in cur.fetchall()]
            # The agents they spawned, and theirs, died with them: cancelled
            # with the same reason (the step runs again and spawns anew), also
            # those a graceful stop had already left cancelled.
            descendants: list[str] = []
            if superseded:
                cur.execute(
                    "WITH RECURSIVE family AS ("
                    "SELECT id FROM agent_runs WHERE tenant_id = %s AND parent_run_id = ANY(%s::uuid[]) "
                    "UNION SELECT child.id FROM agent_runs child "
                    "JOIN family f ON child.parent_run_id = f.id WHERE child.tenant_id = %s) "
                    "UPDATE agent_runs SET status = 'cancelled', error_message = %s, "
                    "completed_at = COALESCE(completed_at, NOW()) "
                    "WHERE id IN (SELECT id FROM family) "
                    "AND status IN ('pending', 'running', 'cancelled') "
                    "AND COALESCE(error_message, '') <> %s RETURNING id::text",
                    (run.tenant_id, superseded, run.tenant_id, reason, reason),
                )
                descendants = [str(r[0]) for r in cur.fetchall()]
            conn.commit()
        # What those runs left open inside the engine (a spawn) sent nothing
        # outward; their real outward writes stay uncertain, fenced by target.
        from robothor.engine.runtime import effects

        effects.settle_engine_internal(run.tenant_id, superseded + descendants, note=reason)
        return len(superseded)
