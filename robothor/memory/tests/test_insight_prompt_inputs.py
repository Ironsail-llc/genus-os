"""A generated insight depends on all fact rows sent to its model."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from robothor.memory import lifecycle, withdrawal

FACTS = [
    {"id": 1, "fact_text": "The review is on Wednesday.", "category": "time", "entities": []},
    {"id": 2, "fact_text": "The agenda needs a draft.", "category": "work", "entities": []},
    {"id": 3, "fact_text": "The hall needs booking.", "category": "place", "entities": []},
]


class Cursor:
    def __init__(self, facts: list[dict]):
        self.facts = facts
        self.calls: list[tuple[str, tuple]] = []
        self.result = []

    def execute(self, sql: str, params: tuple = ()) -> None:
        self.calls.append((sql, params))
        if "SELECT id, fact_text, category, entities" in sql:
            ids = params[0] if "id = ANY" in sql else [r["id"] for r in self.facts]
            self.result = [r.copy() for r in self.facts if r["id"] in ids]
        elif "WITH RECURSIVE inputs" in sql:
            self.result = [(params[1],)]  # The reviewed row has no earlier summaries.
        elif "INSERT INTO memory_insights" in sql:
            self.result = [(42,)]
        elif "SELECT count(*)" in sql:
            self.result = [(0,)]
        else:
            self.result = []

    def fetchall(self):
        return self.result

    def fetchone(self):
        return self.result[0] if self.result else None


class Connection:
    def __init__(self, cursor: Cursor):
        self._cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self, **_kwargs):
        return self._cursor


@pytest.mark.asyncio
@pytest.mark.parametrize("edit_before_publish", [False, True])
async def test_insight_tracks_uncited_prompt_input(monkeypatch, edit_before_publish):
    rows = [r.copy() for r in FACTS]
    cursor = Cursor(rows)
    monkeypatch.setattr(lifecycle, "get_connection", lambda: Connection(cursor))
    monkeypatch.setattr(lifecycle, "_find_similar_insight", AsyncMock(return_value=False))
    monkeypatch.setattr(lifecycle.llm_client, "get_embedding_async", AsyncMock(return_value=[0.1]))

    async def generate(**kwargs):
        assert "The hall needs booking" in kwargs["prompt"]
        return json.dumps(
            {
                "insights": [
                    {
                        "insight_text": "The review agenda should include the room booking.",
                        "source_fact_ids": [1, 2],
                    }
                ]
            }
        )

    monkeypatch.setattr(lifecycle.generation, "generate", generate)
    (draft,) = await lifecycle.discover_cross_domain_insights(tenant_id="synthetic")
    assert {r["id"] for r in draft["_sources"]} == {1, 2, 3}
    if edit_before_publish:
        rows[2]["fact_text"] = "The room was cancelled."
        assert await lifecycle.store_insight(draft, tenant_id="synthetic") is None
        assert not any("INSERT INTO memory_insights" in sql for sql, _ in cursor.calls)
        return

    assert await lifecycle.store_insight(draft, tenant_id="synthetic") == 42
    insert = next(params for sql, params in cursor.calls if "INSERT INTO memory_insights" in sql)
    assert insert[1] == [1, 2]
    assert insert[-1].adapted == {"draft_input_ids": ["3"]}


def test_withdrawal_matches_uncited_prompt_input(monkeypatch):
    cursor = Cursor([])
    monkeypatch.setattr(withdrawal, "linked_summaries", lambda *_a, **_k: [])
    monkeypatch.setattr(withdrawal, "_archived_sources", lambda *_a, **_k: [3])
    withdrawal.invalidate_fact_evidence(Connection(cursor), tenant_id="synthetic", fact_id=3)
    sql, params = next(
        (sql, params) for sql, params in cursor.calls if "UPDATE memory_insights" in sql
    )
    assert "draft_input_ids" in sql
    assert params == ("synthetic", [3], ["3"])

    cursor.calls.clear()
    withdrawal.recall_impact(cursor, tenant_id="synthetic", fact_id=3)
    preview_sql, preview_params = next(
        (sql, params) for sql, params in cursor.calls if "FROM memory_insights" in sql
    )
    assert "draft_input_ids" in preview_sql
    assert preview_params == params


@pytest.mark.asyncio
async def test_discovery_separates_changed_inputs_from_real_duplicates(monkeypatch):
    cursor = Cursor(FACTS)
    draft = {
        "insight_text": "The meeting schedule requires a hall booking.",
        "source_fact_ids": [1, 2],
        "_sources": FACTS,
    }
    older = {**draft, "_sources": [*FACTS[:2], {**FACTS[2], "fact_text": "Use a tent."}]}
    monkeypatch.setattr(lifecycle, "get_connection", lambda: Connection(cursor))
    monkeypatch.setattr(lifecycle.llm_client, "get_embedding_async", AsyncMock(return_value=[0.1]))
    monkeypatch.setattr(
        lifecycle, "_find_similar_insight", AsyncMock(side_effect=[True, False, False])
    )
    monkeypatch.setattr(
        lifecycle,
        "discover_cross_domain_insights",
        AsyncMock(return_value=[draft, older, draft]),
    )

    results = await lifecycle.run_insight_discovery(tenant_id="synthetic")
    assert results["deduped"] == 1
    assert results["skipped_stale"] == 1
    assert results["stored"] == 1
    assert results["discovered"] == 3
    assert sum("INSERT INTO memory_insights" in sql for sql, _ in cursor.calls) == 1
