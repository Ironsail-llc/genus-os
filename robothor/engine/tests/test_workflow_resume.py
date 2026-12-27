"""Interrupted workflow runs resume from the first step that had not completed.

A hook or cron workflow run cut off by an engine stop (graceful) or a crash
(found at the next start still ``running`` with no live owner) carries on, as
the same run, from the first step that had not completed. Completed steps keep
their stored output and never run again; the step that was in flight runs
again from its start; an agent step in flight runs as a new agent run, and the
interrupted agent run is cancelled, never also resumed on its own. A run is
resumed a bounded number of times, then fails.

The database is an in-memory ledger shared across engine "restarts": each
restart is a new ``WorkflowEngine`` over the same ledger, the old engine's
owner no longer alive. A crash is the ledger as it stood at the moment the
process died: nothing the dying engine would have written afterwards lands.
"""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine import dedup
from robothor.engine.hooks import STREAM_PREFIX, EventHooks, retry_stream_key
from robothor.engine.models import AgentConfig, RunStatus, WorkflowRun
from robothor.engine.tests.test_workflow_burst_drain import FakeRedis, VirtualTime
from robothor.engine.workflow import WorkflowEngine, parse_workflow

STREAM = f"{STREAM_PREFIX}platform"
EVENT = "platform.case.updated"
GROUP = "engine"
AGENT = "example-agent"

#: The fake database's lease: an owner's run is taken over only once its last
#: beat is this old (as ``workflow_resume.LEASE_STALE_SECONDS``).
LEASE_SECONDS = 180.0


@pytest.fixture(autouse=True)
def _clean_locks(monkeypatch):
    monkeypatch.delenv("ROBOTHOR_HA_DEDUP_ENABLED", raising=False)
    monkeypatch.delenv("ROBOTHOR_HA_LEADER_ENABLED", raising=False)
    dedup.clear()
    yield
    dedup.clear()


def _json(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


class Ledger:
    """``workflow_runs``, ``workflow_run_steps`` and ``agent_runs``, in memory.

    Attached to each engine in place of its database writes and its resume
    store; survives the engine, as the database does.
    """

    def __init__(self) -> None:
        self.runs: dict[str, dict[str, Any]] = {}
        self.steps: list[dict[str, Any]] = []
        self.agent_runs: dict[str, dict[str, Any]] = {}
        self.alive: set[str] = set()
        self.failing_end_writes = 0
        self.failing_start_writes = 0
        #: The database clock, in seconds: what a run's lease beat records.
        self.now = 0.0

    def _beat(self, context: dict[str, Any]) -> dict[str, Any]:
        """A run's context as written: its lease beat set when it records an owner."""
        if isinstance(context.get("_resume"), dict):
            context["_resume"]["beat"] = self.now
        return context

    # ── the engine's own writes ──

    def attach(self, engine: WorkflowEngine) -> WorkflowEngine:
        ledger = self

        def run_start(run: WorkflowRun, wf: Any) -> None:
            if ledger.failing_start_writes:
                ledger.failing_start_writes -= 1
                return  # the database refused the write; the run goes on
            ledger.runs[run.id] = {
                "workflow_id": run.workflow_id,
                "tenant_id": run.tenant_id,
                "trigger_type": run.trigger_type,
                "trigger_detail": run.trigger_detail,
                "correlation_id": run.correlation_id,
                "status": run.status.value,
                "context": ledger._beat(_json(run.context)),
                "started_at": run.started_at,
                "error_message": None,
            }

        def mark_running(run: WorkflowRun) -> None:
            run.status = RunStatus.RUNNING
            run.started_at = datetime.now(UTC)
            if run.id in ledger.runs:
                ledger.runs[run.id].update(status="running", started_at=run.started_at)

        def run_end(run: WorkflowRun) -> bool:
            if ledger.failing_end_writes:
                ledger.failing_end_writes -= 1
                return False  # the database refused the write
            if run.id in ledger.runs:
                ledger.runs[run.id].update(
                    status=run.status.value,
                    context=_json(run.context),
                    error_message=run.error_message,
                )
            return True

        def step_start(run: WorkflowRun, result: Any, *, redispatch: bool = False) -> None:
            if redispatch:
                close(run, "failed", "superseded by a retry of the same step", result.step_id)
            ledger.steps.append(
                {
                    "run_id": run.id,
                    "step_id": result.step_id,
                    "step_type": result.step_type.value,
                    "status": "running",
                    "error_message": None,
                }
            )

        def step_end(run: WorkflowRun, result: Any) -> None:
            run_row = ledger.runs.get(run.id)
            stored = run_row["context"].get("_resume", {}).get("owner") if run_row else None
            mine = run.context.get("_resume", {}).get("owner")
            if run_row is not None and stored != mine:
                from robothor.engine.workflow_resume import RunTakenOver

                raise RunTakenOver(run.id)
            for row in ledger.steps:
                if (
                    row["run_id"] == run.id
                    and row["step_id"] == result.step_id
                    and row["status"] == "running"
                ):
                    row.update(status=result.status.value, error_message=result.error_message)
                    break
            else:
                ledger.steps.append(
                    {
                        "run_id": run.id,
                        "step_id": result.step_id,
                        "step_type": result.step_type.value,
                        "status": result.status.value,
                        "error_message": result.error_message,
                    }
                )
            # The step's row and the run's context land together; a step
            # written while the engine stops does not renew the lease.
            if run_row is not None:
                context = _json(run.context)
                run_row["context"] = context if engine.stopped else ledger._beat(context)

        def close(run: WorkflowRun, status: Any, message: str, step_id: str = "") -> None:
            for row in ledger.steps:
                if (
                    row["run_id"] == run.id
                    and row["status"] == "running"
                    and (not step_id or row["step_id"] == step_id)
                ):
                    row.update(status=getattr(status, "value", status), error_message=message)

        engine._persist_run_start = run_start  # type: ignore[method-assign]
        engine._mark_run_running = mark_running  # type: ignore[method-assign]
        engine._persist_run_end = run_end  # type: ignore[method-assign]
        engine._persist_step_start = step_start  # type: ignore[method-assign]
        engine._persist_step = step_end  # type: ignore[method-assign]
        engine._close_running_steps = close  # type: ignore[method-assign]
        engine._resume_store = FakeStore(self, engine.config.tenant_id)  # type: ignore[attr-defined]
        self.alive.add(engine.owner)
        return engine

    def crash(self, engine: WorkflowEngine) -> None:
        """The engine is gone: its lock is free and, by the next look, its lease lapsed."""
        self.alive.discard(engine.owner)
        for row in self.runs.values():
            marker = row["context"].get("_resume")
            owned = isinstance(marker, dict) and marker.get("owner") == engine.owner
            if owned and "beat" in marker:
                marker["beat"] = self.now - LEASE_SECONDS - 1

    def snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(
            {"runs": self.runs, "steps": self.steps, "agent_runs": self.agent_runs}
        )

    def restore(self, snap: dict[str, Any]) -> None:
        self.runs, self.steps, self.agent_runs = (
            snap["runs"],
            snap["steps"],
            snap["agent_runs"],
        )

    # ── reads for assertions ──

    def rows(self, run_id: str, step_id: str) -> list[dict[str, Any]]:
        return [r for r in self.steps if r["run_id"] == run_id and r["step_id"] == step_id]


class FakeStore:
    """The resume store's contract, over the ledger (the SQL is tested on Postgres)."""

    def __init__(self, ledger: Ledger, tenant_id: str) -> None:
        self.ledger = ledger
        self.tenant_id = tenant_id
        self.owner = ""

    def hold(self, owner: str) -> None:
        self.owner = owner
        self.ledger.alive.add(owner)

    def ensure_held(self, owner: str) -> bool:
        self.hold(owner)
        return True

    def release(self) -> None:
        self.ledger.alive.discard(self.owner)

    def beat(self, owner: str, run_ids: list[str]) -> list[str]:
        """Renew ``owner``'s lease on its runs; the ones another owner has claimed."""
        others = []
        for run_id in run_ids:
            row = self.ledger.runs.get(run_id)
            marker = (row or {}).get("context", {}).get("_resume")
            if not isinstance(marker, dict):
                continue
            if marker.get("owner") == owner:
                marker["beat"] = self.ledger.now
            elif marker.get("owner"):
                others.append(run_id)
        return others

    def expire(self, owner: str) -> None:
        """A graceful stop: ``owner``'s runs carry no lease, so a restart takes them at once."""
        for row in self.ledger.runs.values():
            marker = row["context"].get("_resume")
            if isinstance(marker, dict) and marker.get("owner") == owner:
                marker.pop("beat", None)

    def interrupted(self) -> list[tuple[str, str]]:
        return [
            (run_id, row["context"]["_resume"]["owner"])
            for run_id, row in self.ledger.runs.items()
            if row["tenant_id"] == self.tenant_id
            and row["status"] == "running"
            and "_resume" in row["context"]
        ]

    def claim(self, run_id: str, owner: str) -> Any:
        from robothor.engine.workflow_resume import ResumeClaim

        row = self.ledger.runs.get(run_id)
        if row is None or "_resume" not in row["context"]:
            return ResumeClaim(outcome="unknown")
        if row["status"] not in ("running", "pending"):
            return ResumeClaim(outcome="finished")
        held_by = row["context"]["_resume"]["owner"]
        beat = row["context"]["_resume"].get("beat")
        leased = beat is not None and self.ledger.now - beat < LEASE_SECONDS
        if held_by == owner or held_by in self.ledger.alive or leased:
            return ResumeClaim(outcome="live")
        count = int(row["context"]["_resume"].get("count", 0)) + 1
        row["context"]["_resume"] = {
            **row["context"]["_resume"],
            "owner": owner,
            "count": count,
            "beat": self.ledger.now,
        }
        row["status"] = "running"
        in_flight = []
        for step in self.ledger.steps:
            if step["run_id"] == run_id and step["status"] == "running":
                in_flight.append((step["step_id"], step["step_type"]))
                step.update(status="failed", error_message="interrupted")
        run = WorkflowRun(
            id=run_id,
            workflow_id=row["workflow_id"],
            tenant_id=row["tenant_id"],
            trigger_type=row["trigger_type"],
            trigger_detail=row["trigger_detail"],
            correlation_id=row["correlation_id"],
            status=RunStatus.RUNNING,
            started_at=row["started_at"],
            context=copy.deepcopy(row["context"]),
        )
        return ResumeClaim(outcome="claimed", run=run, in_flight=in_flight, resumes=count)

    def supersede_agent_runs(self, run: WorkflowRun, step_ids: list[str], reason: str) -> int:
        details = {f"workflow:{run.workflow_id}:{s}" for s in step_ids}
        n = 0
        for agent_run in self.ledger.agent_runs.values():
            if (
                agent_run["trigger_detail"] in details
                and agent_run["correlation_id"] == (run.correlation_id or run.id)
                and agent_run["status"] in ("running", "pending", "cancelled")
            ):
                agent_run.update(status="cancelled", error_message=reason)
                n += 1
        return n


class Tools:
    """``runner.registry.execute``: records every call; a gated tool waits for its gate."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.entered: dict[str, asyncio.Event] = {}

    def gate(self, name: str) -> asyncio.Event:
        self.gates[name] = asyncio.Event()
        self.entered[name] = asyncio.Event()
        return self.gates[name]

    async def execute(self, name: str, args: dict[str, Any], **kw: Any) -> dict[str, Any]:
        self.calls.append((name, dict(args)))
        if name in self.gates:
            self.entered[name].set()
            await self.gates[name].wait()
        return {"tool": name, "n": len(self.calls), "echo": args}

    def count(self, name: str) -> int:
        return sum(1 for n, _ in self.calls if n == name)

    def args(self, name: str) -> list[dict[str, Any]]:
        return [a for n, a in self.calls if n == name]


def _three_tools(trigger: str = "cron", **extra: Any) -> dict[str, Any]:
    triggers = (
        [{"type": "cron", "cron": "0 * * * *"}]
        if trigger == "cron"
        else [{"type": "hook", "stream": "platform", "event_type": EVENT}]
    )
    return {
        "id": "example-flow",
        "triggers": triggers,
        "steps": [
            {"id": "s1", "type": "tool", "tool_name": "first", "tool_args": {"ref": "a"}},
            {
                "id": "s2",
                "type": "tool",
                "tool_name": "slow",
                "tool_args": {"after": "{{ steps.s1.tool_output.n }}"},
            },
            {
                "id": "s3",
                "type": "tool",
                "tool_name": "last",
                "tool_args": {"first": "{{ steps.s1.tool_output.n }}"},
            },
        ],
        **extra,
    }


def _engine(engine_config: Any, ledger: Ledger, tools: Tools, *defs: dict[str, Any]) -> Any:
    runner = MagicMock()
    runner.registry.execute = AsyncMock(side_effect=tools.execute)
    engine = WorkflowEngine(engine_config, runner=runner)
    for data in defs:
        wf = parse_workflow(data)
        engine._workflows[wf.id] = wf
    return ledger.attach(engine)


async def _until(predicate: Any, limit: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + limit
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.005)


async def _resume_all(engine: Any) -> None:
    """An engine start: resume what the last one left, and wait for it."""
    tasks = await engine.resume_interrupted_runs()
    if tasks:
        await asyncio.gather(*tasks)


async def _interrupt_in_s2(
    engine_config: Any, ledger: Ledger, tools: Tools, data: dict[str, Any], *, crash: bool
) -> tuple[str, Any]:
    """Start a run, stop the engine while step s2 is in flight. The run's id."""
    first = _engine(engine_config, ledger, tools, data)
    gate = tools.gate("slow")
    task = asyncio.create_task(
        first.execute(data["id"], trigger_type="cron", trigger_detail="cron:example-flow")
    )
    await _until(tools.entered["slow"].is_set)
    (run_id,) = list(ledger.runs)
    snap = ledger.snapshot()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    if crash:
        # A crash runs no handler: the database is as it stood when s2 began.
        ledger.restore(snap)
    ledger.crash(first)
    gate.set()
    del tools.gates["slow"]
    return run_id, first


class TestShutdownMidToolStep:
    @pytest.mark.asyncio
    async def test_the_run_resumes_at_the_interrupted_step_and_completes(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        run_id, _ = await _interrupt_in_s2(engine_config, ledger, tools, data, crash=False)

        # Stopped, not finished: the run is not marked cancelled.
        assert ledger.runs[run_id]["status"] == "running"

        second = _engine(engine_config, ledger, tools, data)
        await _resume_all(second)

        assert ledger.runs[run_id]["status"] == "completed"
        assert len(ledger.runs) == 1  # the same run, not a new one
        assert tools.count("first") == 1  # completed: never run again
        assert tools.count("slow") == 2  # in flight: run again from its start
        assert tools.count("last") == 1
        # Later steps read the completed step's stored output.
        first_n = str(tools.args("slow")[0]["after"])
        assert tools.args("slow")[1]["after"] == first_n
        assert tools.args("last")[0]["first"] == first_n

    @pytest.mark.asyncio
    async def test_a_completed_step_keeps_its_one_row(self, engine_config) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        run_id, _ = await _interrupt_in_s2(engine_config, ledger, tools, data, crash=False)
        await _resume_all(_engine(engine_config, ledger, tools, data))

        assert [r["status"] for r in ledger.rows(run_id, "s1")] == ["completed"]
        s2 = [r["status"] for r in ledger.rows(run_id, "s2")]
        assert s2[-1] == "completed" and len(s2) == 2
        assert [r["status"] for r in ledger.rows(run_id, "s3")] == ["completed"]


class TestCrashMidToolStep:
    @pytest.mark.asyncio
    async def test_the_next_start_finds_and_resumes_the_run(self, engine_config) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        run_id, _ = await _interrupt_in_s2(engine_config, ledger, tools, data, crash=True)
        assert ledger.runs[run_id]["status"] == "running"

        await _resume_all(_engine(engine_config, ledger, tools, data))

        assert ledger.runs[run_id]["status"] == "completed"
        assert (tools.count("first"), tools.count("slow"), tools.count("last")) == (1, 2, 1)

    @pytest.mark.asyncio
    async def test_a_run_whose_owner_is_alive_is_left_alone(self, engine_config) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        first = _engine(engine_config, ledger, tools, data)
        gate = tools.gate("slow")
        task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
        await _until(tools.entered["slow"].is_set)

        # Another engine (a second replica) starts while the first still runs it.
        other = _engine(engine_config, ledger, tools, data)
        await _resume_all(other)
        assert tools.count("slow") == 1

        gate.set()
        run = await task
        assert run.status == RunStatus.COMPLETED
        assert (tools.count("first"), tools.count("slow"), tools.count("last")) == (1, 1, 1)


class TestALiveEngineNeverResumesItsOwnRuns:
    @pytest.mark.asyncio
    async def test_a_scan_during_a_stop_claims_nothing(self, engine_config) -> None:
        """The watchdog may scan after the scheduler cancelled a run, before the process ends."""
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        engine = _engine(engine_config, ledger, tools, data)
        tools.gate("slow")
        task = asyncio.create_task(engine.execute(data["id"], trigger_type="cron"))
        await _until(tools.entered["slow"].is_set)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        await _resume_all(engine)  # the same, still live, engine
        (run_id,) = list(ledger.runs)
        assert tools.count("slow") == 1
        assert ledger.runs[run_id]["context"]["_resume"]["count"] == 0

    @pytest.mark.asyncio
    async def test_a_run_whose_end_write_failed_is_recorded_not_run_again(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        engine = _engine(engine_config, ledger, tools, data)
        ledger.failing_end_writes = 1
        run = await engine.execute(data["id"], trigger_type="cron")
        assert run.status == RunStatus.COMPLETED
        assert ledger.runs[run.id]["status"] == "running"  # the write was lost

        await _resume_all(engine)
        assert ledger.runs[run.id]["status"] == "completed"  # written on the next scan
        assert (tools.count("first"), tools.count("slow"), tools.count("last")) == (1, 1, 1)

    @pytest.mark.asyncio
    async def test_the_lost_end_is_written_again_off_the_event_loop(self, engine_config) -> None:
        """The database write blocks: the watchdog's scan must not stall the loop with it."""
        import threading

        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        engine = _engine(engine_config, ledger, tools, data)
        ledger.failing_end_writes = 1
        run = await engine.execute(data["id"], trigger_type="cron")
        write, threads = engine._persist_run_end, []

        def watched(run: WorkflowRun) -> bool:
            threads.append(threading.current_thread())
            return write(run)

        engine._persist_run_end = watched
        await _resume_all(engine)
        assert ledger.runs[run.id]["status"] == "completed"
        assert threads and threading.main_thread() not in threads


class TestTakenOverRunStops:
    @pytest.mark.asyncio
    async def test_an_engine_whose_run_was_claimed_elsewhere_stops_at_its_next_step(
        self, engine_config
    ) -> None:
        """Another engine claimed the run (its owner looked dead): this one goes no further."""
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        engine = _engine(engine_config, ledger, tools, data)
        gate = tools.gate("slow")
        task = asyncio.create_task(engine.execute(data["id"], trigger_type="cron"))
        await _until(tools.entered["slow"].is_set)
        (run_id,) = list(ledger.runs)
        ledger.runs[run_id]["context"]["_resume"] = {"owner": "elsewhere", "count": 1}

        gate.set()
        run = await task
        assert tools.count("last") == 0  # no step after the claim
        assert ledger.runs[run_id]["status"] == "running"  # the other engine's to finish
        assert run.status != RunStatus.COMPLETED


class TestOwnerGrace:
    def test_with_ha_an_owner_must_stay_unreachable_for_the_grace_period(self) -> None:
        from robothor.engine.workflow_resume import OwnerWatch

        now = [0.0]
        watch = OwnerWatch(grace_seconds=90, clock=lambda: now[0])
        assert watch.dead("a", lock_free=True) is False  # first seen free
        now[0] = 30
        assert watch.dead("a", lock_free=False) is False  # it took its lock back
        now[0] = 40
        assert watch.dead("a", lock_free=True) is False  # free again: a new wait
        now[0] = 120
        assert watch.dead("a", lock_free=True) is False
        now[0] = 131
        assert watch.dead("a", lock_free=True) is True

    def test_without_ha_a_free_lock_is_a_dead_owner(self) -> None:
        from robothor.engine.workflow_resume import OwnerWatch

        assert OwnerWatch(grace_seconds=0, clock=lambda: 0.0).dead("a", lock_free=True)

    def test_the_grace_applies_only_under_ha(self, monkeypatch) -> None:
        from robothor.engine.workflow_resume import OWNER_GRACE_SECONDS, ResumeStore

        assert ResumeStore("test-tenant")._watch.grace_seconds == 0
        monkeypatch.setenv("ROBOTHOR_HA_LEADER_ENABLED", "1")
        assert ResumeStore("test-tenant")._watch.grace_seconds == OWNER_GRACE_SECONDS
        assert OWNER_GRACE_SECONDS >= 90  # longer than the owner's 60 s re-take


class _AdvisoryLocks:
    """Postgres session advisory locks: one exclusive holder, or any number of shared ones."""

    def __init__(self) -> None:
        self.exclusive: dict[str, object] = {}
        self.shared: dict[str, list[object]] = {}
        self.on_probe: Any = None

    def cursor(self, session: object) -> Any:
        locks = self

        class Cursor:
            def execute(self, sql: str, params: tuple[str]) -> None:
                key = params[0]
                held = key in locks.exclusive
                if "pg_try_advisory_lock_shared" in sql:
                    self.row = (not held,)
                    if not held:
                        locks.shared.setdefault(key, []).append(session)
                elif "pg_try_advisory_lock" in sql:
                    self.row = (not held and not locks.shared.get(key),)
                    if self.row[0]:
                        locks.exclusive[key] = session
                elif "pg_advisory_unlock_shared" in sql:
                    locks.shared[key].remove(session)
                elif "pg_advisory_unlock" in sql:
                    del locks.exclusive[key]
                if locks.on_probe is not None and self.row == (True,) and "unlock" not in sql:
                    probe, locks.on_probe = locks.on_probe, None
                    probe()

            def fetchone(self) -> tuple[bool]:
                return self.row

        return Cursor()


class TestConcurrentProbesOfADeadOwner:
    def test_two_probes_at_once_both_find_the_owner_dead(self) -> None:
        """Parallel resumes probe the same dead owner: neither probe may hide it from the other."""
        from robothor.engine.workflow_resume import ResumeStore

        store, locks, seen = ResumeStore("test-tenant"), _AdvisoryLocks(), []
        # While the first probe holds its probe lock, the second probes.
        locks.on_probe = lambda: seen.append(store._owner_alive(locks.cursor("b"), "gone"))
        seen.append(store._owner_alive(locks.cursor("a"), "gone"))
        assert seen == [False, False]


class TestFleetRunsAreNotResumed:
    @pytest.mark.asyncio
    async def test_a_managed_fleet_cron_run_is_cancelled_as_before(self, engine_config) -> None:
        """A fleet run is admitted by its schedule (release, generation); a resume would not be."""
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        engine = _engine(engine_config, ledger, tools, data)
        tools.gate("slow")
        task = asyncio.create_task(
            engine.execute(data["id"], trigger_type="cron", trigger_detail="fleet:release-1:3")
        )
        await _until(tools.entered["slow"].is_set)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        ledger.crash(engine)
        (run_id,) = list(ledger.runs)
        assert ledger.runs[run_id]["status"] == "cancelled"

        await _resume_all(_engine(engine_config, ledger, tools, data))
        assert tools.count("slow") == 1


class TestManualRunsAreNotResumed:
    @pytest.mark.asyncio
    async def test_a_manual_run_stopped_mid_run_is_cancelled_as_before(self, engine_config) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        engine = _engine(engine_config, ledger, tools, data)
        tools.gate("slow")
        task = asyncio.create_task(
            engine.execute(data["id"], trigger_type="manual", user_id="alice", user_role="owner")
        )
        await _until(tools.entered["slow"].is_set)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        (run_id,) = list(ledger.runs)
        assert ledger.runs[run_id]["status"] == "cancelled"


class TestALiveCliRunIsNotTakenOver:
    @pytest.mark.asyncio
    async def test_the_daemon_scan_leaves_a_run_started_by_another_live_process(
        self, engine_config
    ) -> None:
        """A one-off engine (a CLI run) never scans; its run is still live while it runs."""
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        cli = _engine(engine_config, ledger, tools, data)
        ledger.alive.discard(cli.owner)  # a fresh process: no lock taken yet
        gate = tools.gate("slow")
        task = asyncio.create_task(
            cli.execute(data["id"], trigger_type="manual", user_id="alice", user_role="owner")
        )
        await _until(tools.entered["slow"].is_set)
        (run_id,) = list(ledger.runs)

        await _resume_all(_engine(engine_config, ledger, tools, data))  # the daemon's tick
        assert ledger.runs[run_id]["status"] == "running"

        gate.set()
        run = await task
        assert run.status == RunStatus.COMPLETED
        assert ledger.runs[run_id]["status"] == "completed"


class _Agent:
    """``runner.execute``: an agent run per call, recorded in the ledger's ``agent_runs``."""

    def __init__(self, ledger: Ledger) -> None:
        self.ledger = ledger
        self.calls = 0
        self.gate: asyncio.Event | None = None
        self.entered = asyncio.Event()

    async def execute(self, **kw: Any) -> Any:
        self.calls += 1
        run_id = f"agent-run-{self.calls}"
        self.ledger.agent_runs[run_id] = {
            "trigger_detail": kw["trigger_detail"],
            "correlation_id": kw["correlation_id"],
            "status": "running",
            "error_message": None,
        }
        self.entered.set()
        if self.gate is not None:
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                self.ledger.agent_runs[run_id].update(
                    status="cancelled", error_message="Cancelled: engine shutdown mid-run"
                )
                raise
        self.ledger.agent_runs[run_id]["status"] = "completed"
        run = MagicMock()
        run.id = run_id
        run.output_text = "done"
        run.status.value = "completed"
        run.error_message = None
        return run


def _agent_flow() -> dict[str, Any]:
    return {
        "id": "example-agent-flow",
        "triggers": [{"type": "cron", "cron": "0 * * * *"}],
        "steps": [
            {"id": "s1", "type": "tool", "tool_name": "first", "tool_args": {}},
            {"id": "think", "type": "agent", "agent_id": AGENT, "message": "go"},
            {"id": "s3", "type": "tool", "tool_name": "last", "tool_args": {}},
        ],
    }


def _patch_agent():
    return (
        patch(
            "robothor.engine.config.load_agent_config_or_reason",
            return_value=(AgentConfig(id=AGENT, name=AGENT), ""),
        ),
        patch("robothor.engine.delivery.deliver", new=AsyncMock()),
    )


class TestAgentStepInFlight:
    @pytest.mark.asyncio
    async def test_one_new_agent_run_and_the_interrupted_one_cancelled(self, engine_config) -> None:
        ledger, tools = Ledger(), Tools()
        agent = _Agent(ledger)
        agent.gate = asyncio.Event()
        data = _agent_flow()
        load, deliver = _patch_agent()
        with load, deliver:
            first = _engine(engine_config, ledger, tools, data)
            first.runner.execute = AsyncMock(side_effect=agent.execute)
            task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
            await _until(agent.entered.is_set)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            ledger.crash(first)
            (run_id,) = list(ledger.runs)

            agent.gate = None
            second = _engine(engine_config, ledger, tools, data)
            second.runner.execute = AsyncMock(side_effect=agent.execute)
            await _resume_all(second)

        assert ledger.runs[run_id]["status"] == "completed"
        assert agent.calls == 2  # the interrupted run, then exactly one new run
        old, new = ledger.agent_runs["agent-run-1"], ledger.agent_runs["agent-run-2"]
        assert old["status"] == "cancelled"
        assert "workflow resume" in old["error_message"]
        assert run_id in old["error_message"]
        assert new["status"] == "completed"
        assert (tools.count("first"), tools.count("last")) == (1, 1)

    def test_agent_resume_never_resumes_a_workflow_agent_run(self, monkeypatch) -> None:
        """With in-flight agent resume on, a workflow's agent run is the workflow's to redo."""
        from robothor.engine.resume import ResumeCandidate, resumable

        monkeypatch.setenv("ROBOTHOR_RESUME_IN_FLIGHT", "1")
        workflow_run = ResumeCandidate(
            run_id="agent-run-1",
            agent_id=AGENT,
            resume_attempts=0,
            has_checkpoint=True,
            trigger_type="workflow",
        )
        chat_run = ResumeCandidate(
            run_id="agent-run-2",
            agent_id=AGENT,
            resume_attempts=0,
            has_checkpoint=True,
            trigger_type="telegram",
        )
        assert resumable([workflow_run, chat_run]) == [chat_run]

    def test_the_agent_resume_scan_reads_each_runs_trigger(self) -> None:
        from robothor.engine import daemon

        class Cursor:
            def execute(self, sql: str, params: Any = None) -> None:
                self.sql = sql

            def fetchall(self) -> list[tuple[Any, ...]]:
                return [("agent-run-1", AGENT, 0, "", "test-tenant", "workflow")]

        class Conn:
            def __enter__(self) -> Conn:
                return self

            def __exit__(self, *a: Any) -> bool:
                return False

            def cursor(self) -> Cursor:
                return Cursor()

        with (
            patch("robothor.db.connection.get_connection", return_value=Conn()),
            patch(
                "robothor.engine.checkpoint.CheckpointManager.load_latest", return_value=object()
            ),
            patch("robothor.engine.runtime.controls.stopped", return_value=False),
        ):
            (candidate,) = daemon._resume_scan("test-tenant")
        assert candidate.trigger_type == "workflow"


class TestResumeLimit:
    @pytest.mark.asyncio
    async def test_a_run_interrupted_too_often_fails_with_a_clear_error(
        self, engine_config
    ) -> None:
        from robothor.engine.workflow import MAX_WORKFLOW_RESUMES

        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        run_id, _ = await _interrupt_in_s2(engine_config, ledger, tools, data, crash=True)
        # Every resume dies in s2 again: a step that crashes the engine.
        for _ in range(MAX_WORKFLOW_RESUMES):
            engine = _engine(engine_config, ledger, tools, data)
            tools.gate("slow")
            snap: dict[str, Any] = {}

            async def crash_in_s2(engine: Any = engine, snap: dict[str, Any] = snap) -> None:
                await _until(tools.entered["slow"].is_set)
                snap.update(ledger.snapshot())
                for task in list(engine._resuming.values()):
                    task.cancel()

            watcher = asyncio.create_task(crash_in_s2())
            tasks = await engine.resume_interrupted_runs()
            await watcher
            await asyncio.gather(*tasks, return_exceptions=True)
            ledger.restore(snap)
            ledger.crash(engine)
            tools.gates.pop("slow").set()

        assert tools.count("slow") == 1 + MAX_WORKFLOW_RESUMES
        last = _engine(engine_config, ledger, tools, data)
        await _resume_all(last)

        row = ledger.runs[run_id]
        assert row["status"] == "failed"
        assert str(MAX_WORKFLOW_RESUMES) in row["error_message"]
        assert "resume" in row["error_message"].lower()
        assert "s2" in row["error_message"]
        assert tools.count("slow") == 1 + MAX_WORKFLOW_RESUMES  # not run again
        assert tools.count("last") == 0


class TestApprovalRunsStillResume:
    @pytest.mark.asyncio
    async def test_a_suspended_run_resumes_at_its_gate_as_before(self, engine_config) -> None:
        from robothor.engine.models import WorkflowStepStatus

        ledger, tools = Ledger(), Tools()
        data = {
            "id": "example-gated",
            "triggers": [{"type": "cron", "cron": "0 * * * *"}],
            "steps": [
                {"id": "s1", "type": "tool", "tool_name": "first", "tool_args": {}},
                {"id": "gate", "type": "approval", "prompt": "ok?"},
                {"id": "s3", "type": "tool", "tool_name": "slow", "tool_args": {}},
            ],
        }
        engine = _engine(engine_config, ledger, tools, data)
        asked: list[str] = []

        async def approval(step: Any, run: Any, result: Any) -> None:
            asked.append(step.id)
            result.status = (
                WorkflowStepStatus.WAITING if len(asked) == 1 else WorkflowStepStatus.COMPLETED
            )

        engine._run_approval_step = approval  # type: ignore[method-assign]
        run = await engine.execute(data["id"], trigger_type="cron")
        assert run.status == RunStatus.AWAITING_APPROVAL
        ledger.runs[run.id]["status"] = "awaiting_approval"

        # Not an interrupted run: the start-up resume leaves it to its approver.
        await _resume_all(_engine(engine_config, ledger, tools, data))
        assert tools.count("slow") == 0

        def load(run_id: str) -> Any:
            row = ledger.runs[run_id]
            return (
                WorkflowRun(
                    id=run_id,
                    workflow_id=row["workflow_id"],
                    tenant_id=row["tenant_id"],
                    trigger_type=row["trigger_type"],
                    status=RunStatus.AWAITING_APPROVAL,
                    context=copy.deepcopy(row["context"]),
                ),
                row["context"]["_resume_step"],
            )

        engine._load_suspended_run = load  # type: ignore[method-assign]
        gate = tools.gate("slow")
        task = asyncio.create_task(engine.resume_run(run.id))
        await _until(tools.entered["slow"].is_set)
        # While it runs, the stored resume point is still there: a restart
        # now leaves the run to resume at its gate, not stranded.
        assert ledger.runs[run.id]["context"].get("_resume_step") == "gate"
        gate.set()
        resumed = await task
        assert resumed.status == RunStatus.COMPLETED
        assert (tools.count("first"), tools.count("slow")) == (1, 1)
        assert asked == ["gate", "gate"]


class TestParallelBranches:
    @pytest.mark.asyncio
    async def test_a_finished_branch_is_not_run_again(self, engine_config) -> None:
        ledger, tools = Ledger(), Tools()
        data = {
            "id": "example-fan",
            "triggers": [{"type": "cron", "cron": "0 * * * *"}],
            "steps": [
                {
                    "id": "fan",
                    "type": "parallel",
                    "parallel_steps": [
                        {"id": "quick", "type": "tool", "tool_name": "first", "tool_args": {}},
                        {"id": "long", "type": "tool", "tool_name": "slow", "tool_args": {}},
                    ],
                },
                {"id": "s3", "type": "tool", "tool_name": "last", "tool_args": {}},
            ],
        }
        first = _engine(engine_config, ledger, tools, data)
        gate = tools.gate("slow")
        task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
        await _until(lambda: tools.entered["slow"].is_set() and tools.count("first") == 1)
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        ledger.crash(first)
        gate.set()
        del tools.gates["slow"]

        await _resume_all(_engine(engine_config, ledger, tools, data))
        (run_id,) = list(ledger.runs)
        assert ledger.runs[run_id]["status"] == "completed"
        assert (tools.count("first"), tools.count("slow"), tools.count("last")) == (1, 2, 1)


class TestStaleRunReaper:
    def test_the_reaper_leaves_a_resumable_run_to_the_resume(self) -> None:
        from robothor.engine import daemon

        executed: list[str] = []

        class Cursor:
            rowcount = 0

            def execute(self, sql: str, params: Any = None) -> None:
                executed.append(sql)

        class Conn:
            def __enter__(self) -> Conn:
                return self

            def __exit__(self, *a: Any) -> bool:
                return False

            def cursor(self) -> Cursor:
                return Cursor()

            def commit(self) -> None:
                pass

        with patch("robothor.db.connection.get_connection", return_value=Conn()):
            daemon._cleanup_stale_workflow_runs("test-tenant")
        (sql,) = [s for s in executed if "UPDATE workflow_runs" in s]
        assert "_resume" in sql  # a run the resume owns is not reaped as stuck


# ── The hook backlog hands a started event's run to the resume ─────────


def _keyed_flow() -> dict[str, Any]:
    return {
        "id": "example-keyed",
        "concurrency_key": "{{ event.payload.case }}",
        "triggers": [{"type": "hook", "stream": "platform", "event_type": EVENT}],
        "steps": [
            {
                "id": "s1",
                "type": "tool",
                "tool_name": "first",
                "tool_args": {"e": "{{ event.id }}"},
            },
            {"id": "s2", "type": "tool", "tool_name": "slow", "tool_args": {"e": "{{ event.id }}"}},
            {"id": "s3", "type": "tool", "tool_name": "last", "tool_args": {"e": "{{ event.id }}"}},
        ],
    }


def _hooks(engine_config: Any, engine: Any, redis: FakeRedis) -> EventHooks:
    hooks = EventHooks(engine_config, MagicMock())
    hooks.workflow_engine = engine
    hooks._event_triggers = {"platform": []}
    retry = retry_stream_key(STREAM, GROUP)
    hooks._prefixed_to_bare = {STREAM: "platform", retry: "platform"}
    hooks._retry_key = {STREAM: retry, retry: retry}
    hooks._source_key = {retry: STREAM}
    hooks.backlog.bind(redis)
    return hooks


async def _publish(hooks: EventHooks, redis: FakeRedis, n: int, case: str = "c1") -> None:
    for i in range(n):
        payload = json.dumps({"case": case}).encode()
        data = {b"type": EVENT.encode(), b"id": f"evt-{i}".encode(), b"payload": payload}
        await hooks._dispatch(STREAM, f"{i + 1}-0".encode(), data, redis, GROUP)


class TestBacklogResume:
    @pytest.mark.asyncio
    async def test_a_started_event_is_resumed_and_a_same_key_event_waits_for_it(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        data = _keyed_flow()
        redis = FakeRedis(VirtualTime())
        first = _engine(engine_config, ledger, tools, data)
        hooks = _hooks(engine_config, first, redis)
        gate = tools.gate("slow")
        await _publish(hooks, redis, 2)
        await _until(tools.entered["slow"].is_set)
        assert [a["e"] for a in tools.args("first")] == ["evt-0"]  # evt-1 waits on its key

        await hooks.backlog.stop(timeout=0)
        ledger.crash(first)
        gate.set()
        del tools.gates["slow"]

        second = _engine(engine_config, ledger, tools, data)
        hooks = _hooks(engine_config, second, redis)
        tasks = await second.resume_interrupted_runs()
        await hooks.resume_workflow_backlog(redis)
        await _until(lambda: tools.count("last") == 2)
        await asyncio.gather(*tasks)
        await hooks.backlog.stop()

        order = [(n, a["e"]) for n, a in tools.calls]
        assert order == [
            ("first", "evt-0"),
            ("slow", "evt-0"),
            ("slow", "evt-0"),  # resumed: the interrupted step again
            ("last", "evt-0"),
            ("first", "evt-1"),  # the same key's next event, only after
            ("slow", "evt-1"),
            ("last", "evt-1"),
        ]
        assert len(ledger.runs) == 2  # evt-0 kept its run; evt-1 has one
        assert {r["status"] for r in ledger.runs.values()} == {"completed"}
        assert await redis.xlen(hooks.backlog.key("example-keyed")) == 0

    @pytest.mark.asyncio
    async def test_the_backlog_alone_resumes_a_started_event(self, engine_config) -> None:
        """Without the start-up scan, the backlog still reruns the event, once."""
        ledger, tools = Ledger(), Tools()
        data = _three_tools(trigger="hook")
        redis = FakeRedis(VirtualTime())
        first = _engine(engine_config, ledger, tools, data)
        hooks = _hooks(engine_config, first, redis)
        gate = tools.gate("slow")
        await _publish(hooks, redis, 1)
        await _until(tools.entered["slow"].is_set)
        await hooks.backlog.stop(timeout=0)
        ledger.crash(first)
        gate.set()
        del tools.gates["slow"]

        second = _engine(engine_config, ledger, tools, data)
        hooks = _hooks(engine_config, second, redis)
        await hooks.resume_workflow_backlog(redis)
        await _until(lambda: tools.count("last") == 1)
        await hooks.backlog.stop()

        (run_id,) = list(ledger.runs)
        assert ledger.runs[run_id]["status"] == "completed"
        assert (tools.count("first"), tools.count("slow"), tools.count("last")) == (1, 2, 1)
        assert await redis.xlen(hooks.backlog.key("example-flow")) == 0


# ── With the concurrency-key branch: lent lane slots, a stop that starts nothing ──


class TestResumedRunLendsItsSlot:
    @pytest.mark.asyncio
    async def test_a_resumed_run_waiting_on_a_busy_agent_gives_its_slot_back(
        self, engine_config, monkeypatch
    ) -> None:
        """A cron run holding the agent and queued for the only slot is not stalled."""
        from robothor.engine import lanes

        ledger, tools = Ledger(), Tools()
        agent = _Agent(ledger)
        agent.gate = asyncio.Event()
        data = _agent_flow()
        load, deliver = _patch_agent()
        with load, deliver:
            first = _engine(engine_config, ledger, tools, data)
            first.runner.execute = AsyncMock(side_effect=agent.execute)
            task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
            await _until(agent.entered.is_set)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            ledger.crash(first)
            agent.gate = None

            monkeypatch.setattr(lanes, "_LANES", lanes.ExecutionLanes(background_limit=1))
            cron_ran = asyncio.Event()

            async def cron_holding_the_agent() -> None:
                try:
                    async with lanes.run_slot(lanes.Lane.BACKGROUND):
                        cron_ran.set()
                finally:
                    await dedup.release(AGENT)

            assert await dedup.try_acquire(AGENT)  # the cron took its agent first
            second = _engine(engine_config, ledger, tools, data)
            second.runner.execute = AsyncMock(side_effect=agent.execute)
            tasks = await second.resume_interrupted_runs()
            await _until(lambda: tools.count("first") == 1 and second._live)
            await asyncio.sleep(0.05)  # the resumed step is waiting for the agent
            cron = asyncio.ensure_future(cron_holding_the_agent())
            await asyncio.wait_for(cron_ran.wait(), timeout=5)
            await asyncio.gather(*tasks)
            await cron

        (run_id,) = list(ledger.runs)
        assert ledger.runs[run_id]["status"] == "completed"
        assert agent.calls == 2
        assert lanes.get_lanes().snapshot()["background"]["active"] == 0


class TestStopLeavesUnstartedEvents:
    @pytest.mark.asyncio
    async def test_an_event_a_stop_left_unstarted_starts_normally_at_the_next_start(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        data = _keyed_flow()
        redis = FakeRedis(VirtualTime())
        first = _engine(engine_config, ledger, tools, data)
        hooks = _hooks(engine_config, first, redis)
        gate = tools.gate("slow")
        await _publish(hooks, redis, 2)
        await _until(tools.entered["slow"].is_set)
        stopping = asyncio.ensure_future(hooks.backlog.stop(timeout=1))
        await asyncio.sleep(0.05)
        gate.set()  # evt-0 ends inside the stop's grace window
        await stopping
        del tools.gates["slow"]
        ledger.crash(first)
        assert [a["e"] for a in tools.args("first")] == ["evt-0"]  # evt-1 not started

        second = _engine(engine_config, ledger, tools, data)
        hooks = _hooks(engine_config, second, redis)
        tasks = await second.resume_interrupted_runs()
        await hooks.resume_workflow_backlog(redis)
        await _until(lambda: tools.count("last") == 2)
        await asyncio.gather(*tasks)
        await hooks.backlog.stop()

        assert [a["e"] for a in tools.args("first")] == ["evt-0", "evt-1"]
        assert len(ledger.runs) == 2
        counts = sorted(r["context"]["_resume"]["count"] for r in ledger.runs.values())
        assert counts == [0, 0]  # neither was resumed: evt-1 started as a new run
        assert {r["status"] for r in ledger.runs.values()} == {"completed"}
        assert await redis.xlen(hooks.backlog.key("example-keyed")) == 0


# ── Review round 2 ──


class TestAMissingRunRowIsNotATakeover:
    @pytest.mark.asyncio
    async def test_a_run_whose_start_write_failed_still_runs_every_step(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        engine = _engine(engine_config, ledger, tools, data)
        ledger.failing_start_writes = 1
        run = await engine.execute(data["id"], trigger_type="cron")
        assert run.status == RunStatus.COMPLETED
        assert (tools.count("first"), tools.count("slow"), tools.count("last")) == (1, 1, 1)


class TestBacklogWaitsThroughTheOwnerGrace:
    @pytest.mark.asyncio
    async def test_a_started_event_keeps_its_place_while_its_owner_looks_alive(
        self, engine_config, monkeypatch
    ) -> None:
        """Under HA a crashed owner looks alive for a while: its event waits, and so does its key."""
        from robothor.engine import workflow_backlog

        monkeypatch.setattr(workflow_backlog, "ERROR_RETRY_SECONDS", 0.01)
        ledger, tools = Ledger(), Tools()
        data = _keyed_flow()
        redis = FakeRedis(VirtualTime())
        first = _engine(engine_config, ledger, tools, data)
        hooks = _hooks(engine_config, first, redis)
        gate = tools.gate("slow")
        await _publish(hooks, redis, 2)
        await _until(tools.entered["slow"].is_set)
        await hooks.backlog.stop(timeout=0)
        gate.set()
        del tools.gates["slow"]
        # Crashed, but within the grace the new leader still finds it alive.
        second = _engine(engine_config, ledger, tools, data)
        grace = {"left": 3}
        claim = second._resume_store.claim

        def claim_after_grace(run_id: str, owner: str) -> Any:
            if grace["left"]:
                grace["left"] -= 1
                from robothor.engine.workflow_resume import ResumeClaim

                return ResumeClaim(outcome="live")
            ledger.crash(first)
            return claim(run_id, owner)

        second._resume_store.claim = claim_after_grace
        hooks = _hooks(engine_config, second, redis)
        await hooks.resume_workflow_backlog(redis)  # the backlog alone, no scan
        await _until(lambda: tools.count("last") == 2)
        await hooks.backlog.stop()

        order = [(n, a["e"]) for n, a in tools.calls]
        assert order.index(("last", "evt-0")) < order.index(("first", "evt-1"))
        assert tools.count("first") == 2  # evt-0 once, evt-1 once
        assert await redis.xlen(hooks.backlog.key("example-keyed")) == 0


class _Cursor:
    """A cursor over a database with no row for the run (its start write was lost)."""

    def __init__(self, owner_row: Any) -> None:
        self.owner_row = owner_row
        self.rowcount = 0
        self.sql: list[str] = []

    def execute(self, sql: str, params: Any = None) -> None:
        self.sql.append(sql)
        self.rowcount = 0

    def fetchone(self) -> Any:
        return self.owner_row


class _Conn:
    def __init__(self, cur: _Cursor) -> None:
        self.cur = cur

    def __enter__(self) -> _Conn:
        return self

    def __exit__(self, *a: Any) -> bool:
        return False

    def cursor(self) -> _Cursor:
        return self.cur

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


class TestTheStepWriteFence:
    def _persist(self, engine_config: Any, owner_row: Any) -> _Cursor:
        from robothor.engine.models import WorkflowStepResult, WorkflowStepStatus, WorkflowStepType

        engine = WorkflowEngine(engine_config, runner=MagicMock())
        run = WorkflowRun(workflow_id="example-flow", context={"_resume": {"owner": engine.owner}})
        result = WorkflowStepResult(
            step_id="s1", step_type=WorkflowStepType.TOOL, status=WorkflowStepStatus.COMPLETED
        )
        cur = _Cursor(owner_row)
        with patch("robothor.db.connection.get_connection", return_value=_Conn(cur)):
            engine._persist_step(run, result)
        return cur

    def test_no_run_row_is_not_a_takeover(self, engine_config) -> None:
        cur = self._persist(engine_config, None)  # raises nothing
        assert any("workflow_run_steps" in s for s in cur.sql)  # the step is still written

    def test_a_row_held_by_another_owner_is_a_takeover(self, engine_config) -> None:
        from robothor.engine.workflow_resume import RunTakenOver

        with pytest.raises(RunTakenOver):
            self._persist(engine_config, ("elsewhere",))


class TestCancelledResumeFreesTheAgent:
    @pytest.mark.asyncio
    async def test_a_resumed_run_stopped_while_requeued_for_its_slot_frees_the_agent_lock(
        self, engine_config, monkeypatch
    ) -> None:
        from robothor.engine import lanes

        ledger, tools = Ledger(), Tools()
        agent = _Agent(ledger)
        agent.gate = asyncio.Event()
        data = _agent_flow()
        load, deliver = _patch_agent()
        with load, deliver:
            first = _engine(engine_config, ledger, tools, data)
            first.runner.execute = AsyncMock(side_effect=agent.execute)
            task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
            await _until(agent.entered.is_set)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            ledger.crash(first)

            monkeypatch.setattr(lanes, "_LANES", lanes.ExecutionLanes(background_limit=1))
            assert await dedup.try_acquire(AGENT)  # another run holds the agent
            second = _engine(engine_config, ledger, tools, data)
            second.runner.execute = AsyncMock(side_effect=agent.execute)
            (resume,) = await second.resume_interrupted_runs()
            await _until(lambda: tools.count("first") == 1 and bool(second._live))
            await asyncio.sleep(0.05)  # the resumed step waits for the agent, slot lent

            slot_taken, hold_slot = asyncio.Event(), asyncio.Event()

            async def other_run() -> None:
                async with lanes.run_slot(lanes.Lane.BACKGROUND):
                    slot_taken.set()
                    await dedup.release(AGENT)  # the agent is free; the slot is not
                    await hold_slot.wait()

            other = asyncio.ensure_future(other_run())
            await asyncio.wait_for(slot_taken.wait(), timeout=5)
            await _until(lambda: dedup.is_running(AGENT))  # the resumed step took it
            resume.cancel()  # the engine stops while the step queues for its slot
            with pytest.raises(asyncio.CancelledError):
                await resume
            hold_slot.set()
            await other

        assert not dedup.is_running(AGENT)  # the lock the step took is freed
        (run_id,) = list(ledger.runs)
        assert ledger.runs[run_id]["status"] == "running"  # left to resume again


# ── QA: a manual run cut off by a restart is closed, not left running ──


class TestAnInterruptedManualRunIsClosed:
    @pytest.mark.asyncio
    async def test_the_next_start_cancels_it_with_the_reason(self, engine_config) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        first = _engine(engine_config, ledger, tools, data)
        tools.gate("slow")
        task = asyncio.create_task(
            first.execute(data["id"], trigger_type="manual", user_id="alice", user_role="owner")
        )
        await _until(tools.entered["slow"].is_set)
        (run_id,) = list(ledger.runs)
        snap = ledger.snapshot()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        ledger.restore(snap)  # a crash: no handler wrote anything
        ledger.crash(first)
        assert ledger.runs[run_id]["status"] == "running"

        await _resume_all(_engine(engine_config, ledger, tools, data))

        row = ledger.runs[run_id]
        assert row["status"] == "cancelled"
        assert "engine restarted mid-run" in row["error_message"]
        assert "manual runs are not resumed" in row["error_message"]
        assert tools.count("slow") == 1 and tools.count("last") == 0

    def test_the_reaper_skips_only_runs_that_resume(self) -> None:
        from robothor.engine import daemon

        executed: list[str] = []

        class Cursor:
            rowcount = 0

            def execute(self, sql: str, params: Any = None) -> None:
                executed.append(sql)

        class Conn:
            def __enter__(self) -> Conn:
                return self

            def __exit__(self, *a: Any) -> bool:
                return False

            def cursor(self) -> Cursor:
                return Cursor()

            def commit(self) -> None:
                pass

        with patch("robothor.db.connection.get_connection", return_value=Conn()):
            daemon._cleanup_stale_workflow_runs("test-tenant")
        (sql,) = [s for s in executed if "UPDATE workflow_runs" in s]
        assert "resumable" in sql  # a run that will not resume is still reaped


# ── The owner's liveness lock: one hold, never a blocking wait ──


class TestOwnerLockHold:
    def test_a_run_start_and_a_scan_holding_at_once_open_one_lock_and_never_wait(self, monkeypatch):
        # A run start (ensure_held, on the loop) and the scan (hold, in a worker
        # thread) both find no lock held yet. Two sessions asking for the same
        # exclusive lock with the blocking form would leave one waiting forever.
        import contextlib
        import threading
        import time as time_mod

        import psycopg2

        from robothor.db import connection as connection_mod
        from robothor.engine.workflow_resume import ResumeStore

        statements: list[str] = []
        connects: list[int] = []

        class _Cursor:
            def __enter__(self) -> _Cursor:
                return self

            def __exit__(self, *_exc: Any) -> None:
                return None

            def execute(self, sql: str, _params: Any = None) -> None:
                statements.append(sql)

            def fetchone(self) -> tuple[bool]:
                return (True,)

        class _Conn:
            autocommit = False

            def cursor(self) -> _Cursor:
                return _Cursor()

            def close(self) -> None:
                return None

        def connect(*_args: Any, **_kwargs: Any) -> _Conn:
            connects.append(1)
            time_mod.sleep(0.05)  # connecting takes a moment: the window for the race
            return _Conn()

        @contextlib.contextmanager
        def get_connection() -> Any:
            yield MagicMock(dsn="dbname=example", info=MagicMock(password="x"))

        monkeypatch.setattr(psycopg2, "connect", connect)
        monkeypatch.setattr(connection_mod, "get_connection", get_connection)

        store = ResumeStore("test-tenant")
        start = threading.Barrier(2)
        held: list[bool] = []

        def scan() -> None:
            start.wait()
            store.hold("owner-1")

        def run_start() -> None:
            start.wait()
            held.append(store.ensure_held("owner-1"))

        threads = [threading.Thread(target=scan), threading.Thread(target=run_start)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        assert held == [True]
        assert len(connects) == 1
        locks = [s for s in statements if "advisory_lock" in s]
        assert locks and all("pg_try_advisory_lock(" in s for s in locks)


class TestStopCancelsResumes:
    @pytest.mark.asyncio
    async def test_a_resumed_run_in_flight_is_left_running_for_the_next_start(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        data["steps"][1]["on_failure"] = "abort"
        run_id, _ = await _interrupt_in_s2(engine_config, ledger, tools, data, crash=False)

        engine = _engine(engine_config, ledger, tools, data)
        tools.gate("slow")
        tasks = await engine.resume_interrupted_runs()
        await _until(tools.entered["slow"].is_set)

        await engine.stop()

        assert tasks and all(t.done() and t.cancelled() for t in tasks)
        assert not engine._resuming
        # Stopped, not finished: the next start resumes it again.
        assert ledger.runs[run_id]["status"] == "running"
        assert tools.count("last") == 0


class TestDaemonStopsWorkflowResumes:
    def test_the_daemon_stops_the_workflow_engine_before_the_pool_and_the_owner_lock(
        self,
    ) -> None:
        import inspect

        from robothor.engine import daemon

        # hooks.stop() only signals its loop, so the resumes stop with the
        # coding jobs; a resume asked for after that starts nothing.
        src = inspect.getsource(daemon.main)
        stop_at = src.index("workflow_engine.stop())")
        assert stop_at < src.index("await _shutdown_mcp_pool()")
        assert stop_at < src.index("workflow_engine.release_owner()")


class _LedgerDb:
    """``get_connection`` over the ledger, for ``_load_suspended_run``'s two reads."""

    def __init__(self, ledger: Ledger) -> None:
        self.ledger = ledger
        self.rows: list[tuple[Any, ...]] = []

    def __call__(self) -> Any:
        import contextlib

        return contextlib.nullcontext(self)

    def cursor(self) -> _LedgerDb:
        return self

    def execute(self, sql: str, params: tuple[Any, ...]) -> None:
        (run_id,) = params
        if "FROM workflow_runs" in sql:
            r = self.ledger.runs[run_id]
            self.rows = [
                (
                    r["workflow_id"],
                    r["tenant_id"],
                    r["trigger_type"],
                    r["trigger_detail"],
                    r["correlation_id"],
                    r["status"],
                    copy.deepcopy(r["context"]),
                    r["started_at"],
                )
            ]
        else:
            self.rows = [
                (s["step_id"], s["step_type"], s["status"])
                for s in self.ledger.steps
                if s["run_id"] == run_id
            ]

    def fetchone(self) -> Any:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows


class TestInterruptedBeforeItsGate:
    @pytest.mark.asyncio
    async def test_an_approved_run_whose_step_was_rerun_completes(
        self, engine_config, monkeypatch
    ) -> None:
        from robothor.db import connection as connection_mod
        from robothor.engine.models import WorkflowStepStatus

        ledger, tools = Ledger(), Tools()
        data = {
            "id": "example-gated",
            "triggers": [{"type": "cron", "cron": "0 * * * *"}],
            "steps": [
                {"id": "s1", "type": "tool", "tool_name": "first", "tool_args": {}},
                {"id": "s2", "type": "tool", "tool_name": "slow", "tool_args": {}},
                {"id": "gate", "type": "approval", "prompt": "ok?"},
                {"id": "s4", "type": "tool", "tool_name": "last", "tool_args": {}},
            ],
        }
        run_id, _ = await _interrupt_in_s2(engine_config, ledger, tools, data, crash=False)

        engine = _engine(engine_config, ledger, tools, data)
        asked: list[str] = []

        async def approval(step: Any, run: Any, result: Any) -> None:
            asked.append(step.id)
            result.status = (
                WorkflowStepStatus.WAITING if len(asked) == 1 else WorkflowStepStatus.COMPLETED
            )

        engine._run_approval_step = approval  # type: ignore[method-assign]
        failures: list[Any] = []
        engine._notify_run_failure = failures.append  # type: ignore[method-assign]
        await _resume_all(engine)
        assert ledger.runs[run_id]["status"] == "awaiting_approval"
        # The interrupted s2 row was closed as failed; its rerun completed.
        assert [r["status"] for r in ledger.rows(run_id, "s2")] == ["failed", "completed"]

        monkeypatch.setattr(connection_mod, "get_connection", _LedgerDb(ledger))
        resumed = await engine.resume_run(run_id)

        assert resumed is not None
        assert resumed.status == RunStatus.COMPLETED
        assert ledger.runs[run_id]["status"] == "completed"
        assert failures == []
        assert tools.count("last") == 1


class TestStopKeepsTheBacklogInOrder:
    @pytest.mark.asyncio
    async def test_a_resume_the_stop_cancels_does_not_let_the_next_event_start(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools(trigger="hook")
        redis = FakeRedis(VirtualTime())
        first = _engine(engine_config, ledger, tools, data)
        hooks = _hooks(engine_config, first, redis)
        tools.gate("slow")
        await _publish(hooks, redis, 2)
        await _until(tools.entered["slow"].is_set)
        await hooks.backlog.stop(timeout=0)
        ledger.crash(first)

        second = _engine(engine_config, ledger, tools, data)
        hooks = _hooks(engine_config, second, redis)
        tools.gate("slow")
        await hooks.resume_workflow_backlog(redis)
        await _until(tools.entered["slow"].is_set)
        await second.stop()
        await asyncio.sleep(0.2)  # the drainer's turn, were the slot free

        assert tools.count("first") == 1  # the next event waits behind the interrupted one
        await hooks.backlog.stop(timeout=0)
        assert await redis.xlen(hooks.backlog.key("example-flow")) == 2


class TestAnOperatorStopFreesTheSlot:
    @pytest.mark.asyncio
    async def test_a_run_cancelled_while_the_engine_runs_lets_the_next_event_start(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools(trigger="hook")
        redis = FakeRedis(VirtualTime())
        engine = _engine(engine_config, ledger, tools, data)
        hooks = _hooks(engine_config, engine, redis)
        gate = tools.gate("slow")
        await _publish(hooks, redis, 2)
        await _until(tools.entered["slow"].is_set)
        assert tools.count("first") == 1

        # An operator stop cancels the task the run's agent call runs in.
        (run_task,) = hooks.backlog._runs["example-flow"]
        run_task.cancel()
        gate.set()
        await _until(lambda: tools.count("first") == 2)  # the next event starts
        await hooks.backlog.stop()


class TestAStoppedEngineStartsNoResume:
    @pytest.mark.asyncio
    async def test_a_scan_or_a_backlog_resume_after_the_stop_starts_nothing(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        run_id, _ = await _interrupt_in_s2(engine_config, ledger, tools, data, crash=False)

        engine = _engine(engine_config, ledger, tools, data)
        await engine.stop()

        assert await engine.resume_interrupted_runs() == []  # the watchdog's tick
        claim = await engine.resume_interrupted(run_id)  # a backlog entry's resume
        assert claim.outcome == "live"  # the backlog keeps the entry and waits
        assert not engine._resuming
        assert tools.count("slow") == 1
        assert ledger.runs[run_id]["status"] == "running"
        assert ledger.runs[run_id]["context"]["_resume"]["count"] == 0  # not claimed


# ── Another engine's run is taken over only once its owner's lease has lapsed ──


class _ClaimDb:
    """The database ``ResumeStore.claim`` reads: one run row, its owner's lock, its clock."""

    def __init__(self, context: dict[str, Any], *, lock_free: bool, now: float) -> None:
        self.context = context
        self.lock_free = lock_free
        self.now = now
        self.rows: list[Any] = []
        self.updated: list[str] = []

    def __call__(self) -> Any:
        import contextlib

        return contextlib.nullcontext(self)

    def cursor(self) -> _ClaimDb:
        return self

    def execute(self, sql: str, params: Any = None) -> None:
        if "FOR UPDATE" in sql:
            row = ("example-flow", "test-tenant", "cron", "cron:x", None, "running")
            self.rows = [(*row, json.dumps(self.context), datetime.now(UTC), self.now)]
        elif "pg_try_advisory_lock_shared" in sql:
            self.rows = [(self.lock_free,)]
        elif sql.startswith("UPDATE workflow_runs"):
            self.updated.append(params[0])
            self.rows = []
        else:
            self.rows = []

    def fetchone(self) -> Any:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[Any]:
        return self.rows

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


class TestTheLease:
    def _claim(self, monkeypatch: Any, marker: dict[str, Any], *, lock_free: bool) -> Any:
        from robothor.db import connection as connection_mod
        from robothor.engine.workflow_resume import ResumeStore

        db = _ClaimDb({"steps": {}, "_resume": marker}, lock_free=lock_free, now=10_000.0)
        monkeypatch.setattr(connection_mod, "get_connection", db)
        return ResumeStore("test-tenant").claim("run-1", "owner-b"), db

    def test_a_free_lock_with_a_fresh_lease_is_a_live_owner(self, monkeypatch) -> None:
        marker = {"owner": "owner-a", "count": 0, "beat": 10_000.0 - 30}
        claim, db = self._claim(monkeypatch, marker, lock_free=True)
        assert claim.outcome == "live"
        assert db.updated == []

    def test_a_free_lock_with_a_lapsed_lease_is_a_dead_owner(self, monkeypatch) -> None:
        from robothor.engine.workflow_resume import LEASE_STALE_SECONDS

        marker = {"owner": "owner-a", "count": 0, "beat": 10_000.0 - LEASE_STALE_SECONDS - 1}
        claim, db = self._claim(monkeypatch, marker, lock_free=True)
        assert claim.outcome == "claimed"
        stored = json.loads(db.updated[0])["_resume"]
        assert (stored["owner"], stored["beat"]) == ("owner-b", 10_000.0)  # its own lease now

    def test_a_run_written_before_leases_is_taken_on_a_free_lock_as_before(
        self, monkeypatch
    ) -> None:
        claim, _ = self._claim(monkeypatch, {"owner": "owner-a", "count": 0}, lock_free=True)
        assert claim.outcome == "claimed"

    def test_a_held_lock_is_a_live_owner_whatever_the_lease(self, monkeypatch) -> None:
        marker = {"owner": "owner-a", "count": 0, "beat": 0.0}
        claim, _ = self._claim(monkeypatch, marker, lock_free=False)
        assert claim.outcome == "live"

    def test_the_lease_outlasts_several_scans(self) -> None:
        from robothor.engine.workflow_resume import LEASE_STALE_SECONDS, SCAN_SECONDS

        assert LEASE_STALE_SECONDS >= 3 * SCAN_SECONDS


class TestAnOwnerThatLostItsLock:
    @pytest.mark.asyncio
    async def test_it_stops_a_run_another_engine_took_over(self, engine_config) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        first = _engine(engine_config, ledger, tools, data)
        gate = tools.gate("slow")
        task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
        try:
            await _until(tools.entered["slow"].is_set)
            (run_id,) = list(ledger.runs)
            # Its lock lost (a dropped connection) and no scan since: the lease lapsed.
            ledger.alive.discard(first.owner)
            ledger.now += LEASE_SECONDS + 1

            second = _engine(engine_config, ledger, tools, data)
            resumes = await second.resume_interrupted_runs()
            marker = ledger.runs[run_id]["context"]["_resume"]
            await _until(lambda: marker is not ledger.runs[run_id]["context"]["_resume"])
            assert ledger.runs[run_id]["context"]["_resume"]["owner"] == second.owner

            await first.resume_interrupted_runs()  # takes its lock back, finds the run gone
            run = await asyncio.wait_for(task, timeout=2)  # stopped, not left running on
            assert run.status != RunStatus.COMPLETED
        finally:
            gate.set()
        await asyncio.gather(*resumes)
        assert ledger.runs[run_id]["status"] == "completed"
        assert tools.count("slow") == 2  # the step in flight runs again under its new owner
        assert tools.count("last") == 1  # only the engine that took it over goes on
        assert ledger.runs[run_id]["context"]["_resume"]["owner"] == second.owner

    @pytest.mark.asyncio
    async def test_a_live_owner_scanning_keeps_its_run(self, engine_config) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        first = _engine(engine_config, ledger, tools, data)
        gate = tools.gate("slow")
        task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
        await _until(tools.entered["slow"].is_set)
        (run_id,) = list(ledger.runs)
        ledger.alive.discard(first.owner)  # lock lost, but it still scans
        for _ in range(4):
            ledger.now += LEASE_SECONDS / 3
            ledger.alive.discard(first.owner)  # the lock keeps failing
            await first.resume_interrupted_runs()
            ledger.alive.discard(first.owner)

        second = _engine(engine_config, ledger, tools, data)
        resumes = await second.resume_interrupted_runs()
        try:
            claims = await asyncio.wait_for(asyncio.gather(*resumes), timeout=2)
        finally:
            gate.set()
        assert [c.outcome for c in claims] == ["live"]
        run = await task
        assert run.status == RunStatus.COMPLETED
        assert tools.count("slow") == 1  # never run twice
        assert ledger.runs[run_id]["context"]["_resume"]["owner"] == first.owner


class TestAPlainRestartResumesAtOnce:
    @pytest.mark.asyncio
    async def test_a_gracefully_stopped_engines_run_needs_no_lease_wait(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        first = _engine(engine_config, ledger, tools, data)
        tools.gate("slow")
        task = asyncio.create_task(first.execute(data["id"], trigger_type="cron"))
        await _until(tools.entered["slow"].is_set)
        (run_id,) = list(ledger.runs)
        # The daemon's shutdown: the engine stops, its runs are cancelled, its lock goes.
        await first.stop()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        first.release_owner()
        tools.gates.pop("slow").set()

        await _resume_all(_engine(engine_config, ledger, tools, data))  # no clock advance
        assert ledger.runs[run_id]["status"] == "completed"
        assert (tools.count("first"), tools.count("slow"), tools.count("last")) == (1, 2, 1)


class TestApprovalSignalScope:
    @pytest.mark.asyncio
    async def test_tool_output_named_approval_rejected_advances_the_resume_cursor(
        self, engine_config
    ) -> None:
        ledger, tools = Ledger(), Tools()
        data = _three_tools()
        engine = _engine(engine_config, ledger, tools, data)
        original = tools.execute

        async def execute(name: str, args: dict[str, Any], **kw: Any) -> dict[str, Any]:
            result = await original(name, args, **kw)
            if name == "first":
                result["approval_rejected"] = {"note": "ordinary tool data"}
            return result

        engine.runner.registry.execute = AsyncMock(side_effect=execute)
        cursor_at_first_write: list[str] = []
        persist_step = engine._persist_step

        def capture(run: WorkflowRun, result: Any) -> None:
            persist_step(run, result)
            if result.step_id == "s1":
                cursor_at_first_write.append(run.context["_resume_cursor"])

        engine._persist_step = capture  # type: ignore[method-assign]
        run = await engine.execute(data["id"], trigger_type="cron")
        assert run.status == RunStatus.COMPLETED
        assert cursor_at_first_write == ["s2"]

    @pytest.mark.asyncio
    async def test_restart_after_that_write_does_not_repeat_the_completed_tool(
        self, engine_config
    ) -> None:
        class SignalTools(Tools):
            async def execute(
                self, name: str, args: dict[str, Any], **kw: Any
            ) -> dict[str, Any]:
                result = await super().execute(name, args, **kw)
                if name == "first":
                    result["approval_rejected"] = {"note": "ordinary tool data"}
                return result

        ledger, tools = Ledger(), SignalTools()
        data = _three_tools()
        run_id, _ = await _interrupt_in_s2(engine_config, ledger, tools, data, crash=True)
        assert ledger.runs[run_id]["context"]["_resume_cursor"] == "s2"

        await _resume_all(_engine(engine_config, ledger, tools, data))
        assert ledger.runs[run_id]["status"] == "completed"
        assert (tools.count("first"), tools.count("slow"), tools.count("last")) == (1, 2, 1)
