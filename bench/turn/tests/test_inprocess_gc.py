"""A full garbage collection must not land in a measured turn by chance."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bench.turn import inprocess_half as half


class _Counter:
    def snapshot(self) -> int:
        return 0

    def delta(self, before: int, after: int) -> int:
        return 0

    def close(self) -> None:
        pass


class _Registry:
    async def drain(self, timeout: float) -> None:
        pass


@pytest.fixture
def events(monkeypatch) -> list[str]:
    seen: list[str] = []

    class Runner:
        def __init__(self, _config: Any) -> None:
            pass

        async def execute(self, **kw: Any) -> Any:
            seen.append(kw["trigger_detail"])
            return SimpleNamespace(id="r", steps=[], status=None, error_message=None)

    config = SimpleNamespace(default_chat_agent="main", tenant_id="test-tenant")
    monkeypatch.setattr("robothor.engine.config.EngineConfig.from_env", lambda: config)
    monkeypatch.setattr("robothor.engine.runner.AgentRunner", Runner)
    monkeypatch.setattr("robothor.engine.tools.set_runner", lambda *_a: None)
    monkeypatch.setattr("robothor.engine.task_registry.get_task_registry", lambda: _Registry())
    monkeypatch.setattr(half, "open_counter", lambda _url, _log: (_Counter(), {}))
    monkeypatch.setattr(half._LlmCalls, "install", lambda self: None)
    monkeypatch.setattr(half._LlmCalls, "uninstall", lambda self: None)
    monkeypatch.setattr("gc.collect", lambda: seen.append("collect") or 0)
    # The run freezes the heap after its warm-up turn; a real freeze would
    # outlive this test and change collection for the rest of the session.
    monkeypatch.setattr("gc.freeze", lambda: None)
    return seen


def _run(runs: int) -> None:
    half.run_inprocess(
        runs=runs,
        agent="",
        message="hi",
        model="",
        db_url="",
        settle_ms=0,
        log=lambda _line: None,
    )


def test_every_turn_starts_from_a_fresh_collection(events) -> None:
    _run(runs=3)
    turns = [i for i, event in enumerate(events) if event != "collect"]
    assert [events[i] for i in turns] == [
        "telegram:bench-0",
        "telegram:bench-1",
        "telegram:bench-2",
    ]
    # The collection after the warm-up turn is extra; what matters is that
    # no turn starts without one directly before it.
    assert all(i > 0 and events[i - 1] == "collect" for i in turns)
