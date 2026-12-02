"""The skipped-window command reads and writes as the tenant it was given.

Its tables are under forced row-level security, so a query made while the
connection is bound to the process's own tenant sees none of another tenant's
rows: the status would report nothing skipped and a retry would do nothing.
"""

from __future__ import annotations

from typing import Any

import pytest

from robothor.db.connection import current_tenant_scope
from robothor.memory import conversation_skips as skips

OTHER = "other-tenant"
WINDOW = {"session_key": "telegram:1", "start_ref": 1, "end_ref": 2, "reason": "unparseable"}


@pytest.mark.asyncio
async def test_the_status_reads_bound_to_the_given_tenant(monkeypatch: Any) -> None:
    seen: list[Any] = []

    def listed(tenant_id: str) -> list[dict[str, Any]]:
        seen.append(current_tenant_scope())
        return []

    monkeypatch.setattr(skips, "_skipped", listed)
    await skips.retry_skipped(OTHER)
    assert seen == [OTHER]


@pytest.mark.asyncio
async def test_a_retry_runs_bound_to_the_given_tenant(monkeypatch: Any) -> None:
    seen: list[Any] = []

    async def retried(tenant_id: str, window: dict[str, Any]) -> bool:
        seen.append(current_tenant_scope())
        return True

    monkeypatch.setattr(skips, "_skipped", lambda tenant_id: [dict(WINDOW)])
    monkeypatch.setattr(skips, "_retry_one", retried)
    report = await skips.retry_skipped(OTHER, apply=True)
    assert seen == [OTHER] and report["retried"] == 1


@pytest.mark.asyncio
async def test_the_scope_ends_with_the_call(monkeypatch: Any) -> None:
    monkeypatch.setattr(skips, "_skipped", lambda tenant_id: [])
    before = current_tenant_scope()
    await skips.retry_skipped(OTHER)
    assert current_tenant_scope() == before
