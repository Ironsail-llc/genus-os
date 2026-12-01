"""Tests for startup GC freeze helper."""

from __future__ import annotations

from unittest.mock import patch

from robothor.engine.startup import freeze_startup_gc


def test_freeze_startup_gc_collects_then_freezes() -> None:
    calls: list[str] = []

    with (
        patch("robothor.engine.startup.gc.collect", side_effect=lambda: calls.append("collect")),
        patch("robothor.engine.startup.gc.freeze", side_effect=lambda: calls.append("freeze")),
        patch("robothor.engine.startup.gc.get_freeze_count", return_value=12345),
    ):
        frozen = freeze_startup_gc()

    assert calls == ["collect", "freeze"]
    assert frozen == 12345


def test_freeze_startup_gc_never_raises() -> None:
    with (
        patch("robothor.engine.startup.gc.collect", side_effect=RuntimeError("boom")),
    ):
        assert freeze_startup_gc() == 0
