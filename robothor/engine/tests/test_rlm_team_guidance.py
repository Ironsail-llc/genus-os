"""Current public staff guidance reaches both deep-reason memory reads."""

from __future__ import annotations

import inspect
import json
from contextlib import contextmanager
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from robothor.engine import rlm_tool, services
from robothor.knowledge import team
from robothor.memory import recall

TENANT = "test-team-a"
ITEM = {
    "id": "3228a642-7145-4930-9d1d-6dd2faaa4f2c",
    "title": "Project review",
    "body": "Team reviews happen on Friday. A holiday moves the review to Monday.",
    "version": 3,
}
FACT = {
    "id": 213,
    "fact_text": "Reviews happen on Wednesday.",
    "category": "schedule",
    "confidence": 0.7,
    "similarity": 0.9,
}


@pytest.fixture
def teaching(monkeypatch):
    monkeypatch.setattr(services, "get_service", lambda name: team.team_knowledge)
    search = Mock(return_value=[ITEM])
    monkeypatch.setattr(team, "search_team_knowledge", search)
    facts = AsyncMock(return_value=[FACT])
    monkeypatch.setattr("robothor.memory.facts.search_facts", facts)
    return search, facts


def _read(surface: str, *, tenant_id: str = TENANT, limit: int = 2) -> str:
    if surface == "repl":
        return rlm_tool._make_search_memory_fn(tenant_id=tenant_id)("Project review", limit=limit)
    return (
        rlm_tool._load_context_source(
            {"type": "memory", "query": "Project review", "limit": limit},
            "",
            tenant_id=tenant_id,
        )
        or ""
    )


@pytest.mark.parametrize("surface", ["repl", "preload"])
def test_current_guidance_precedes_inference_on_both_deep_reads(teaching, surface):
    search, facts = teaching
    output = _read(surface)
    assert ITEM["title"] in output and ITEM["body"] in output and "v3" in output
    assert output.index(ITEM["body"]) < output.index(FACT["fact_text"])
    search.assert_called_once_with(
        tenant_id=TENANT, query="Project review", limit=1, purpose="guidance"
    )
    assert facts.await_args.kwargs["tenant_id"] == TENANT
    if surface == "repl":
        rows = json.loads(output)
        assert len(rows) == 2 and rows[0]["source"] == "team_knowledge"
        assert rows[0]["knowledge_id"] == ITEM["id"] and rows[0]["version"] == 3


@pytest.mark.parametrize("surface", ["repl", "preload"])
def test_guidance_fits_the_existing_recall_budget_and_is_never_cut(teaching, monkeypatch, surface):
    monkeypatch.setattr(recall, "recall_context_chars", lambda: 50)
    output = _read(surface)
    assert ITEM["body"] not in output
    assert FACT["fact_text"] in output
    assert "Team reviews happen on Friday" not in output


@pytest.mark.parametrize("surface", ["repl", "preload"])
def test_installed_provider_keeps_priority_over_core_guidance(teaching, monkeypatch, surface):
    search, _ = teaching
    monkeypatch.setattr(services, "get_service", lambda _name: object())
    output = _read(surface)
    assert FACT["fact_text"] in output
    assert ITEM["body"] not in output
    search.assert_not_called()


@pytest.mark.parametrize("surface", ["repl", "preload"])
def test_deep_read_does_not_take_tenant_or_role_from_inner_model(teaching, surface):
    _read(surface, tenant_id="test-team-b")
    search, facts = teaching
    search.assert_called_once_with(
        tenant_id="test-team-b", query="Project review", limit=1, purpose="guidance"
    )
    assert facts.await_args.kwargs["tenant_id"] == "test-team-b"
    if surface == "repl":
        parameters = inspect.signature(rlm_tool._make_search_memory_fn(tenant_id=TENANT)).parameters
        assert "tenant_id" not in parameters and "role" not in parameters


@pytest.mark.integration
def test_only_current_public_guidance_from_the_bound_tenant_reaches_deep_reads(
    scratch_db, monkeypatch
):
    db, _dsn = scratch_db(through="207_team_knowledge")
    a, b = (f"test-teaching-{uuid4().hex}" for _ in range(2))
    with db.cursor() as cur:
        for tenant in (a, b):
            cur.execute(
                "INSERT INTO crm_tenants(id, display_name) VALUES (%s, %s)", (tenant, tenant)
            )
        for tenant, body, staff_only in (
            (a, "Published guidance for team A.", False),
            (a, "Staff-only guidance for team A.", True),
            (b, "Published guidance for team B.", False),
        ):
            cur.execute(
                "INSERT INTO team_knowledge_items "
                "(tenant_id, id, version, title, body, staff_only, updated_by, source) "
                "VALUES (%s, %s, 1, 'Project review', %s, %s, 'test-staff', 'knowledge_page')",
                (tenant, str(uuid4()), body, staff_only),
            )

    @contextmanager
    def local_connection():
        yield db

    monkeypatch.setattr(team, "get_connection", local_connection)
    monkeypatch.setattr(services, "get_service", lambda _name: team.team_knowledge)
    monkeypatch.setattr("robothor.memory.facts.search_facts", AsyncMock(return_value=[]))
    for surface in ("repl", "preload"):
        output = _read(surface, tenant_id=a)
        assert "Published guidance for team A." in output
        assert "Staff-only guidance for team A." not in output
        assert "Published guidance for team B." not in output
        other = _read(surface, tenant_id=b)
        assert "Published guidance for team B." in other
        assert "Published guidance for team A." not in other
