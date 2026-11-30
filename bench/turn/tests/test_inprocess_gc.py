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
    return seen


def _run(warmup: int, runs: int) -> None:
    half.run_inprocess(
        runs=runs,
        warmup=warmup,
        agent="",
        message="hi",
        model="",
        db_url="",
        settle_ms=0,
        log=lambda _line: None,
    )


def test_one_collection_between_the_warmup_and_the_measured_turns(events) -> None:
    _run(warmup=1, runs=4)
    assert events == [
        "telegram:bench-0",
        "collect",
        "telegram:bench-1",
        "telegram:bench-2",
        "telegram:bench-3",
    ]


def test_with_no_warmup_the_collection_comes_before_the_first_turn(events) -> None:
    _run(warmup=0, runs=2)
    assert events == ["collect", "telegram:bench-0", "telegram:bench-1"]


def test_the_cli_passes_its_warmup_count(monkeypatch) -> None:
    from bench.turn import cli

    got: dict[str, Any] = {}

    def fake(**kw: Any) -> dict[str, Any]:
        got.update(kw)
        return {"turns": [], "meta": [], "notes": {}}

    monkeypatch.setattr(half, "run_inprocess", fake)
    args = cli.build_parser().parse_args(["--half", "inprocess", "--runs", "3", "--warmup", "2"])
    cli._drive(args, "inprocess", "")
    assert got["runs"] == 5 and got["warmup"] == 2
