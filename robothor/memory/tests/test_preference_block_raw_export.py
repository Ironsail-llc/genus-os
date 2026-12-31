"""A projected agent read must not become a raw export or hide its limits."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from robothor.cli import exporter
from robothor.engine.tools.handlers.memory import _memory_block_read
from robothor.memory import blocks

TENANT = "synthetic"
RAW = (
    '{"preferences": [{"preference": "Old cited choice", "evidence_fact_ids": [7]}, '
    '{"preference": "Manual staff note"}], "summary": "Old cited choice"}'
)
VISIBLE = '{"preferences": [{"preference": "Manual staff note"}], "summary": "Manual staff note"}'
WRITTEN = datetime(2026, 12, 1, tzinfo=UTC)


def _stored_row(monkeypatch):
    cur = MagicMock()
    cur.fetchone.return_value = (RAW, WRITTEN)
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cur
    conn.__enter__.return_value = conn
    monkeypatch.setattr(blocks, "get_connection", lambda: conn)
    return cur


def test_agent_read_marks_only_a_changed_projection(monkeypatch):
    _stored_row(monkeypatch)
    from robothor.memory import preferences

    monkeypatch.setattr(preferences, "current_preference_content", lambda content, tenant: VISIBLE)
    result = asyncio.run(
        _memory_block_read({"block_name": "preferences"}, SimpleNamespace(tenant_id=TENANT))
    )
    assert result["content"] == VISIBLE
    assert result["filtered"] is True
    assert "read-only" in result["note"].lower()
    assert "write" in result["note"].lower()
    assert RAW not in str(result)

    monkeypatch.setattr(preferences, "current_preference_content", lambda content, tenant: content)
    unchanged = blocks.read_block("preferences", TENANT)
    assert unchanged["content"] == RAW
    assert "filtered" not in unchanged
    assert "note" not in unchanged


def test_preference_evidence_failure_returns_no_raw_or_projected_content(monkeypatch):
    _stored_row(monkeypatch)
    from robothor.memory import preferences

    def unavailable(content, tenant):
        raise ConnectionError("synthetic unavailable evidence")

    monkeypatch.setattr(preferences, "current_preference_content", unavailable)
    result = blocks.read_block("preferences", TENANT)
    assert result["block_name"] == "preferences"
    assert "error" in result
    assert "content" not in result
    assert RAW not in str(result)


def test_export_carries_exact_raw_document_and_keeps_prior_read_count(monkeypatch):
    cur = _stored_row(monkeypatch)
    monkeypatch.setattr(
        blocks, "list_blocks", lambda tenant_id: {"blocks": [{"name": "preferences"}]}
    )
    from robothor.memory import preferences

    monkeypatch.setattr(preferences, "current_preference_content", lambda content, tenant: VISIBLE)
    exported = exporter._export_memory(TENANT)
    assert exported == {"preferences": RAW}
    assert cur.execute.call_count == 1
    assert "read_count = read_count + 1" in cur.execute.call_args.args[0]
