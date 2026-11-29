"""The nightly pass fills in turn windows a conversation is missing, per tenant.

A conversation indexed before windows existed has segments and no windows, so
the conversation leg cannot find it. The window backfill is idempotent (a
conversation that has windows is never selected again), so the nightly
maintenance runs it for every tenant: no tenant is left without that recall
because an operator missed the manual step.
"""

from __future__ import annotations

from typing import Any

import pytest

from robothor.db.connection import current_tenant_scope


def _quiet_ttl(monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, str]]) -> None:
    def chat(days: int, tenant: str) -> int:
        calls.append(("chat", tenant))
        return 0

    def segs(days: int, tenant: str) -> int:
        calls.append(("prune", tenant))
        return 0

    monkeypatch.setattr("robothor.engine.chat_store.cleanup_stale_chat_turns", chat)
    monkeypatch.setattr("robothor.memory.segments.cleanup_stale_segments", segs)


async def test_the_nightly_step_applies_the_window_backfill_for_every_tenant(monkeypatch):
    from robothor.memory import lifecycle

    calls: list[tuple[str, str]] = []
    seen: list[dict[str, Any]] = []
    _quiet_ttl(monkeypatch, calls)

    async def backfill(tenant_id: str, **kw: Any) -> dict[str, Any]:
        calls.append(("backfill", tenant_id))
        seen.append({"tenant": tenant_id, "scope": current_tenant_scope(), **kw})
        return {"conversations": 2, "windows": 5}

    monkeypatch.setattr("robothor.memory.window_backfill.backfill_windows", backfill)

    stats = await lifecycle._chat_ttl_step(["tenant-one", "tenant-two"])

    assert stats["windows_backfilled"] == 10
    assert [s["tenant"] for s in seen] == ["tenant-one", "tenant-two"]
    for s in seen:
        assert s["apply"] is True
        assert s["scope"] == s["tenant"]


async def test_the_backfill_runs_after_the_prune_so_it_never_builds_expiring_windows(
    monkeypatch,
):
    from robothor.memory import lifecycle

    calls: list[tuple[str, str]] = []
    _quiet_ttl(monkeypatch, calls)

    async def backfill(tenant_id: str, **kw: Any) -> dict[str, Any]:
        calls.append(("backfill", tenant_id))
        return {"windows": 0}

    monkeypatch.setattr("robothor.memory.window_backfill.backfill_windows", backfill)

    await lifecycle._chat_ttl_step(["tenant-one"])

    assert calls.index(("prune", "tenant-one")) < calls.index(("backfill", "tenant-one"))


async def test_a_backfill_failure_stops_neither_the_prune_nor_the_next_tenant(monkeypatch):
    from robothor.memory import lifecycle

    calls: list[tuple[str, str]] = []
    _quiet_ttl(monkeypatch, calls)

    async def backfill(tenant_id: str, **kw: Any) -> dict[str, Any]:
        calls.append(("backfill", tenant_id))
        if tenant_id == "tenant-one":
            raise RuntimeError("embedder down")
        return {"windows": 3}

    monkeypatch.setattr("robothor.memory.window_backfill.backfill_windows", backfill)

    stats = await lifecycle._chat_ttl_step(["tenant-one", "tenant-two"])

    assert stats["windows_backfilled"] == 3
    assert ("prune", "tenant-two") in calls
    assert ("backfill", "tenant-two") in calls
