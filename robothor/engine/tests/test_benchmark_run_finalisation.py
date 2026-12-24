"""Finishing a benchmark run leaves nothing behind but the run's own row.

A benchmark run is an evaluation: the engine refuses its CRM and memory writes
and records no pending effects. The finaliser used to undo part of that. For a
run with ``is_benchmark`` set it still

- wrote a ``run_verification`` row to ``agent_guardrail_events`` (the evidence
  table flag promotion counts) and raised the guardrail alert,
- fired the ``AGENT_END`` lifecycle hook (operator shell hooks, the main-agent
  busy flag, the task counter), and
- after a stall, spawned the post-stall memory consolidation for the
  instance's own tenant.

Each case is pinned both ways: the benchmark run stays quiet, and an ordinary
run behaves exactly as before.
"""

from __future__ import annotations

import contextlib
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from robothor.engine.config import EngineConfig
from robothor.engine.models import AgentRun, RunStatus, RunStep, StepType, TriggerType
from robothor.engine.run_context import benchmark_run_scope
from robothor.engine.runner import AgentRunner

#: A claim the run's trace does not support, so verification has a verdict.
_UNSUPPORTED_CLAIM = "Payment confirmed: $270 sent to Alice."


class _Spawns:
    """A task registry that records what was spawned and runs none of it."""

    def __init__(self) -> None:
        self.names: list[str] = []

    def spawn(self, coro: Any, *, name: str | None = None) -> None:
        self.names.append(name or "")
        with contextlib.suppress(Exception):
            coro.close()


def _run(*, is_benchmark: bool) -> AgentRun:
    run = AgentRun(
        id="00000000-0000-0000-0000-0000000000b1",
        tenant_id="test-tenant",
        agent_id="example-agent",
        trigger_type=TriggerType.SUB_AGENT,
        trigger_detail="replay:case-1" if is_benchmark else "cron:daily",
        status=RunStatus.COMPLETED,
        output_text=_UNSUPPORTED_CLAIM,
        is_benchmark=is_benchmark,
    )
    run.steps = [
        RunStep(
            run_id=run.id,
            step_number=1,
            step_type=StepType.TOOL_CALL,
            tool_name="write_file",
            tool_input={"path": "/tmp/note.md", "content": "..."},
            tool_output={"success": True},
        )
    ]
    return run


class TestRunVerificationRecordsNoEvidence:
    @pytest.mark.parametrize("is_benchmark", [True, False])
    def test_guardrail_event_and_alert_only_for_an_ordinary_run(self, is_benchmark: bool) -> None:
        run = _run(is_benchmark=is_benchmark)
        with (
            benchmark_run_scope(is_benchmark, agent_id=run.agent_id, run_id=run.id),
            patch("robothor.engine.feature_flags.run_verification_mode", return_value="alert"),
            patch("robothor.engine.tracking.log_guardrail_event") as event,
            patch("robothor.engine.feature_flags.notify_guardrail_alert") as notify,
        ):
            AgentRunner(EngineConfig())._verify_run_claims(run)

        # The verdict is the run's own record either way.
        assert run.verified_status == "unverified_claims"
        assert event.called is not is_benchmark
        assert notify.called is not is_benchmark


class TestFinishRunFiresNoEndHook:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("is_benchmark", [True, False])
    async def test_agent_end_only_for_an_ordinary_run(self, is_benchmark: bool) -> None:
        run = _run(is_benchmark=is_benchmark)
        spawns = _Spawns()
        hooks = MagicMock()
        with (
            benchmark_run_scope(is_benchmark, agent_id=run.agent_id, run_id=run.id),
            patch("robothor.engine.task_registry.get_task_registry", return_value=spawns),
            patch("robothor.engine.hook_registry.get_hook_registry", return_value=hooks),
        ):
            AgentRunner(EngineConfig())._finish_run(run)

        fired = [n for n in spawns.names if n.startswith("agent-end-hook:")]
        assert hooks.dispatch.called is not is_benchmark
        assert bool(fired) is not is_benchmark
        # The run is still persisted: quiet is not the same as dropped.
        assert any(n.startswith("persist-run:") for n in spawns.names)


class TestNoPostStallConsolidation:
    @pytest.mark.parametrize("is_benchmark", [True, False])
    def test_autodream_only_after_an_ordinary_stall(self, is_benchmark: bool) -> None:
        from robothor.engine.run_lifecycle import spawn_post_stall_autodream

        spawns = _Spawns()
        with (
            benchmark_run_scope(is_benchmark, agent_id="example-agent", run_id="r1"),
            patch("robothor.engine.autodream.is_cooled_down", return_value=True),
            patch("robothor.engine.task_registry.get_task_registry", return_value=spawns),
        ):
            spawn_post_stall_autodream("example-agent", "test-tenant")

        assert bool(spawns.names) is not is_benchmark


class TestObservationVerdictsRecordNoEvidence:
    """``truncation_ledger`` and ``act_observe`` rows are flag-promotion
    evidence too (``robothor/flags/evidence.py``), written by the same
    end-of-run hook as the verification verdict."""

    @pytest.mark.parametrize("is_benchmark", [True, False])
    def test_rows_only_for_an_ordinary_run(self, is_benchmark: bool) -> None:
        from robothor.engine.observation_ledger import LEDGER_ATTR
        from robothor.engine.observation_notes import record_observation_verdicts

        entry = MagicMock()
        entry.sentence.return_value = "a truncated result was never read back"
        ledger = MagicMock()
        ledger.spill_workspaces.return_value = []
        ledger.unresolved.return_value = [entry]
        ledger.unobserved_changes.return_value = ["a change"]
        session = MagicMock()
        setattr(session, LEDGER_ATTR, ledger)
        run = _run(is_benchmark=is_benchmark)
        with (
            benchmark_run_scope(is_benchmark, agent_id=run.agent_id, run_id=run.id),
            patch("robothor.engine.feature_flags.truncation_ledger_mode", return_value="observe"),
            patch("robothor.engine.feature_flags.act_observe_mode", return_value="observe"),
            patch("robothor.engine.observation_notes.act_observe_note", return_value="note"),
            patch("robothor.engine.exec_spill.prune_run_spills"),
            patch("robothor.engine.tracking.log_guardrail_event") as event,
        ):
            record_observation_verdicts(run, session)

        names = sorted(c.kwargs["guardrail_name"] for c in event.call_args_list)
        assert names == ([] if is_benchmark else ["act_observe", "truncation_ledger"])


class _HookSpawns(_Spawns):
    """Like ``_Spawns``, but keeps the end hook so a test can run it."""

    def __init__(self) -> None:
        super().__init__()
        self.end_hooks: list[Any] = []

    def spawn(self, coro: Any, *, name: str | None = None) -> None:
        if (name or "").startswith("agent-end-hook:"):
            self.names.append(name or "")
            self.end_hooks.append(coro)
            return
        super().spawn(coro, name=name)


class _Debouncer:
    def __init__(self) -> None:
        self._main_running = False
        self.started = 0

    def mark_main_started(self) -> None:
        self._main_running = True
        self.started += 1

    async def mark_main_finished(self) -> None:
        self._main_running = False


class TestStartAndEndHooksStayPaired:
    """A run that fires AGENT_START and not AGENT_END leaves the main agent's
    channel-bus busy flag set, so every later wake is parked. A benchmark run
    fires neither; an ordinary run fires both."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("is_benchmark", [True, False])
    async def test_main_busy_flag_is_clear_after_the_run(self, is_benchmark: bool) -> None:
        from robothor.engine.daemon import _register_channel_bus_main_hooks
        from robothor.engine.hook_registry import HookEvent, HookRegistry, LifecycleHook
        from robothor.engine.request_runtime import start_hooks

        registry = HookRegistry()
        _register_channel_bus_main_hooks(registry)
        for event, handler in (
            (HookEvent.AGENT_START, "channel_bus.main_started"),
            (HookEvent.AGENT_END, "channel_bus.main_finished"),
        ):
            registry.register(
                LifecycleHook(
                    event=event,
                    handler_type="python",
                    handler=handler,
                    blocking=True,  # inline, so the test can read the flag after
                    filter={"agent_id": "main"},
                    scope="global",
                )
            )
        run = _run(is_benchmark=is_benchmark)
        run.agent_id = "main"
        session = MagicMock()
        session.run = run
        config = MagicMock()
        config.id = "main"
        debouncer = _Debouncer()
        spawns = _HookSpawns()
        with (
            benchmark_run_scope(is_benchmark, agent_id="main", run_id=run.id),
            patch("robothor.engine.channel_bus.get_debouncer", return_value=debouncer),
            patch("robothor.engine.hook_registry.get_hook_registry", return_value=registry),
            patch("robothor.engine.task_registry.get_task_registry", return_value=spawns),
        ):
            assert await start_hooks(config, session) is registry
            AgentRunner(EngineConfig())._finish_run(run)
            for hook in spawns.end_hooks:
                await hook

        assert debouncer._main_running is False
        assert debouncer.started == (0 if is_benchmark else 1)


class TestMetricTrendCheckRecordsNoEvidence:
    @pytest.mark.parametrize("is_benchmark", [True, False])
    def test_guardrail_event_and_alert_only_for_an_ordinary_run(self, is_benchmark: bool) -> None:
        run = _run(is_benchmark=is_benchmark)
        run.output_text = "Score: 52.8% (down 0.5pp week on week)"
        claim = MagicMock(delta=-0.5)
        violation = MagicMock(label="Score", detail="last figure was 48.6%")
        with (
            benchmark_run_scope(is_benchmark, agent_id=run.agent_id, run_id=run.id),
            patch("robothor.engine.feature_flags.run_verification_mode", return_value="alert"),
            patch("robothor.engine.stat_verification.extract_metric_claims", return_value=[claim]),
            patch(
                "robothor.engine.stat_verification.check_trend_consistency",
                return_value=[violation],
            ),
            patch.object(AgentRunner, "_previous_delivered_output", return_value="Score: 48.6%"),
            patch("robothor.engine.tracking.log_guardrail_event") as event,
            patch("robothor.engine.feature_flags.notify_guardrail_alert") as notify,
        ):
            AgentRunner(EngineConfig())._verify_metric_trends(run)

        assert event.called is not is_benchmark
        assert notify.called is not is_benchmark
