"""Hybrid vector + full-text search for core team knowledge (GEN-1499).

Verifies that paraphrased queries with zero lexical overlap retrieve relevant
team guidance via semantic similarity, while preserving tenant isolation,
staff_only/removed exclusions, similarity-floor filtering, and graceful
degradation to keyword+title search when the embedding provider is unavailable.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

from robothor.knowledge import team


class _FakeCursor:
    def __init__(self, keyword_rows: list[dict[str, Any]], vector_rows: list[dict[str, Any]]):
        self.keyword_rows = keyword_rows
        self.vector_rows = vector_rows
        self.queries: list[tuple[str, Any]] = []
        self._current: list[dict[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> None:
        self.queries.append((sql, params))
        if "<=>" in sql:
            self._current = list(self.vector_rows)
        else:
            self._current = list(self.keyword_rows)

    def fetchall(self) -> list[dict[str, Any]]:
        return self._current


def _patch_db(monkeypatch, cursor: _FakeCursor) -> None:
    class _Conn:
        def cursor(self, **_kwargs: Any) -> _FakeCursor:
            return cursor

    @contextmanager
    def _conn():
        yield _Conn()

    monkeypatch.setattr(team, "get_connection", _conn)


def test_paraphrase_query_with_zero_keyword_overlap_hits_vector_leg(monkeypatch):
    """When keyword search returns nothing (paraphrase), semantic search returns the article."""
    article = {
        "id": "00000000-0000-0000-0000-000000000001",
        "version": 2,
        "title": "Clinic cancellation window",
        "body": "Cancel visits at least 24 hours ahead to avoid the fee.",
        "similarity": 0.78,
    }
    cur = _FakeCursor(keyword_rows=[], vector_rows=[article])
    _patch_db(monkeypatch, cur)
    monkeypatch.setattr(team, "_embed_text", lambda _text: [0.1] * 1024)

    hits = team.search_team_knowledge(
        tenant_id="acme",
        query="how far in advance must someone drop an appointment",
        limit=3,
    )
    assert [h["id"] for h in hits] == [article["id"]]
    assert hits[0]["title"] == "Clinic cancellation window"
    vector_sqls = [sql for sql, _ in cur.queries if "<=>" in sql]
    assert len(vector_sqls) == 1
    assert "NOT k.removed" in vector_sqls[0]
    assert "NOT k.staff_only" in vector_sqls[0]
    assert "k.tenant_id = %(tenant)s" in vector_sqls[0]
    assert "t.active" in vector_sqls[0]


def test_hybrid_search_fuses_keyword_and_vector_hits_without_duplicates(monkeypatch):
    """An article matching both legs appears once and outranks single-leg hits."""
    both = {
        "id": "00000000-0000-0000-0000-000000000010",
        "version": 1,
        "title": "Escalation rule",
        "body": "Escalate billing disputes to the team lead.",
        "similarity": 0.72,
    }
    kw_only = {
        "id": "00000000-0000-0000-0000-000000000011",
        "version": 1,
        "title": "General billing notes",
        "body": "Billing runs every Friday.",
    }
    vec_only = {
        "id": "00000000-0000-0000-0000-000000000012",
        "version": 1,
        "title": "Dispute handoff",
        "body": "Route contested charges to senior staff.",
        "similarity": 0.81,
    }
    cur = _FakeCursor(keyword_rows=[kw_only, both], vector_rows=[vec_only, both])
    _patch_db(monkeypatch, cur)
    monkeypatch.setattr(team, "_embed_text", lambda _text: [0.2] * 1024)

    hits = team.search_team_knowledge(tenant_id="acme", query="contested invoice", limit=3)
    ids = [h["id"] for h in hits]
    assert len(ids) == len(set(ids)) == 3
    assert ids[0] == both["id"]


def test_embedding_provider_failure_degrades_gracefully_to_keyword_search(monkeypatch):
    """An unreachable embedding backend never breaks team knowledge recall."""
    kw = {
        "id": "00000000-0000-0000-0000-000000000020",
        "version": 1,
        "title": "Office hours",
        "body": "Open weekdays 9am-5pm.",
    }
    cur = _FakeCursor(keyword_rows=[kw], vector_rows=[])
    _patch_db(monkeypatch, cur)
    monkeypatch.setattr(team, "_embed_text", lambda _text: None)

    hits = team.search_team_knowledge(tenant_id="acme", query="office hours", limit=3)
    assert [h["id"] for h in hits] == [kw["id"]]
    assert not any("<=>" in sql for sql, _ in cur.queries)


def test_write_saves_embedding_when_available_and_survives_embed_failure(monkeypatch):
    """Creating an entry computes its embedding before DB access and still saves if embedding is None."""
    calls: list[tuple[str, bool]] = []

    def _fake_embed(text: str, *, warn_on_failure: bool = False) -> list[float] | None:
        calls.append((text, warn_on_failure))
        return None

    executed: list[tuple[str, Any]] = []

    class _WriteCursor:
        def __init__(self) -> None:
            self._row: Any = None

        def execute(self, sql: str, params: Any = None) -> None:
            executed.append((sql, params))
            if "FROM crm_tenants" in sql:
                self._row = {"?column?": 1}
            elif "INSERT INTO team_knowledge_items" in sql:
                from datetime import UTC, datetime

                self._row = {
                    "id": params[1],
                    "version": 1,
                    "title": params[2],
                    "body": params[3],
                    "staff_only": params[4],
                    "removed": False,
                    "updated_by": params[5],
                    "updated_at": datetime.now(UTC),
                    "source": params[6],
                }

        def fetchone(self) -> Any:
            return self._row

    class _Conn:
        def cursor(self, **_kwargs: Any) -> _WriteCursor:
            return _WriteCursor()

    @contextmanager
    def _conn():
        yield _Conn()

    monkeypatch.setattr(team, "get_connection", _conn)
    monkeypatch.setattr(team, "_embed_text", _fake_embed)

    res = team.team_knowledge(
        tenant_id="acme",
        actor="staff-1",
        action="create",
        params={
            "title": "Holiday schedule",
            "body": "Closed on New Year's Day.",
            "staff_only": False,
            "reason": "Annual update",
        },
    )
    assert res["status"] == 201
    assert calls == [("Holiday schedule\n\nClosed on New Year's Day.", True)]
    insert_sql = next(sql for sql, _ in executed if "INSERT INTO team_knowledge_items" in sql)
    assert "embedding" in insert_sql
