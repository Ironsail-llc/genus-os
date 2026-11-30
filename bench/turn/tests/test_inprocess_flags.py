"""Every measured turn pays for the governed-flag reads it makes.

The engine reads governed flags through ``robothor.flags.store``, whose cache
lives for a few seconds of wall time. Turns that follow each other faster than
that would find the flags cached for most turns and re-read them in whichever
turn the cache happened to expire in, so the same code gave a different
``db_statements`` tail from run to run.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bench.turn import inprocess_half as half
from robothor.flags import store

FLAGS = ("ROBOTHOR_EXAMPLE_A_MODE", "ROBOTHOR_EXAMPLE_B_MODE")


class _Registry:
    async def drain(self, timeout: float) -> None:
        pass


@pytest.fixture
def flag_reads(monkeypatch) -> list[str]:
    """Database reads of a flag, which the fake counter reports as statements."""
    reads: list[str] = []

    class Counter:
        def snapshot(self) -> int:
            return len(reads)

        def delta(self, before: int, after: int) -> int:
            return after - before

        def close(self) -> None:
            pass

    class Runner:
        def __init__(self, _config: Any) -> None:
            pass

        async def execute(self, **_kw: Any) -> Any:
            for name in FLAGS:
                store.resolve(name)
            return SimpleNamespace(id="r", steps=[], status=None, error_message=None)

    config = SimpleNamespace(default_chat_agent="main", tenant_id="test-tenant")
    monkeypatch.setattr("robothor.engine.config.EngineConfig.from_env", lambda: config)
    monkeypatch.setattr("robothor.engine.runner.AgentRunner", Runner)
    monkeypatch.setattr("robothor.engine.tools.set_runner", lambda *_a: None)
    monkeypatch.setattr("robothor.engine.task_registry.get_task_registry", lambda: _Registry())
    monkeypatch.setattr(half, "open_counter", lambda _url, _log: (Counter(), {}))
    monkeypatch.setattr(half._LlmCalls, "install", lambda self: None)
    monkeypatch.setattr(half._LlmCalls, "uninstall", lambda self: None)
    monkeypatch.setattr(store, "_read_db", lambda name: reads.append(name))
    store.invalidate()
    yield reads
    store.invalidate()


def _statements(runs: int, warmup: int) -> list[int]:
    result = half.run_inprocess(
        runs=runs,
        warmup=warmup,
        agent="",
        message="hi",
        model="",
        db_url="",
        settle_ms=0,
        log=lambda _line: None,
    )
    return [turn["db_statements"] for turn in result["turns"]]


def test_each_turn_counts_its_flag_reads_although_the_cache_is_still_fresh(flag_reads) -> None:
    assert _statements(runs=4, warmup=1) == [len(FLAGS)] * 4


def test_a_new_flag_read_on_the_turn_path_shows_in_every_turn(flag_reads, monkeypatch) -> None:
    monkeypatch.setattr(f"{__name__}.FLAGS", (*FLAGS, "ROBOTHOR_EXAMPLE_C_MODE"))
    assert _statements(runs=3, warmup=0) == [len(FLAGS)] * 3
