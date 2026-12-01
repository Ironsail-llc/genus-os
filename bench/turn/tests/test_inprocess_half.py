"""Tests for bench.turn.inprocess_half warmup GC hygiene."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bench.turn import inprocess_half


def _fake_runner_setup():
    fake_run = SimpleNamespace(
        id="run-1",
        status=SimpleNamespace(value="completed"),
        error_message=None,
        steps=[],
    )
    fake_runner = MagicMock()
    fake_runner.execute = AsyncMock(return_value=fake_run)
    fake_config = SimpleNamespace(default_chat_agent="main", tenant_id="default")
    fake_counter = MagicMock()
    fake_counter.snapshot.return_value = {}
    fake_counter.delta.return_value = 0
    fake_registry = MagicMock()
    fake_registry.drain = AsyncMock(return_value=None)
    return fake_runner, fake_config, fake_counter, fake_registry


@pytest.mark.asyncio
async def test_inprocess_collects_gc_once_after_warmup() -> None:
    fake_runner, fake_config, fake_counter, fake_registry = _fake_runner_setup()
    collect_turns: list[int] = []
    seen_turns = 0

    async def _exec(**kwargs):
        nonlocal seen_turns
        seen_turns += 1
        return fake_runner.execute.return_value

    fake_runner.execute = AsyncMock(side_effect=_exec)

    with (
        patch("robothor.engine.config.EngineConfig.from_env", return_value=fake_config),
        patch("robothor.engine.runner.AgentRunner", return_value=fake_runner),
        patch("robothor.engine.tools.set_runner"),
        patch("robothor.engine.task_registry.get_task_registry", return_value=fake_registry),
        patch.object(inprocess_half, "open_counter", return_value=(fake_counter, {})),
        patch.object(inprocess_half, "_LlmCalls") as mock_llm_cls,
        patch(
            "robothor.engine.startup.freeze_startup_gc",
            side_effect=lambda: collect_turns.append(seen_turns) or 0,
        ),
    ):
        mock_llm_cls.return_value.calls = []
        await inprocess_half._run(
            runs=4,
            agent="main",
            message="ping",
            model="test-model",
            db_url="",
            settle_ms=0,
            log=lambda _: None,
            warmup=1,
        )

    assert collect_turns == [1]


@pytest.mark.asyncio
async def test_inprocess_skips_gc_when_warmup_zero() -> None:
    fake_runner, fake_config, fake_counter, fake_registry = _fake_runner_setup()

    with (
        patch("robothor.engine.config.EngineConfig.from_env", return_value=fake_config),
        patch("robothor.engine.runner.AgentRunner", return_value=fake_runner),
        patch("robothor.engine.tools.set_runner"),
        patch("robothor.engine.task_registry.get_task_registry", return_value=fake_registry),
        patch.object(inprocess_half, "open_counter", return_value=(fake_counter, {})),
        patch.object(inprocess_half, "_LlmCalls") as mock_llm_cls,
        patch("robothor.engine.startup.freeze_startup_gc") as mock_collect,
    ):
        mock_llm_cls.return_value.calls = []
        await inprocess_half._run(
            runs=3,
            agent="main",
            message="ping",
            model="test-model",
            db_url="",
            settle_ms=0,
            log=lambda _: None,
            warmup=0,
        )

    mock_collect.assert_not_called()
