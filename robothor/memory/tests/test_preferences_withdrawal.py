"""Generated preferences follow their still-valid shared fact evidence."""

import json
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from robothor.memory import preferences


class Cursor:
    def __init__(self, rows):
        self.rows = list(rows)
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))

    def fetchone(self):
        return self.rows.pop(0)

    def fetchall(self):
        return self.rows.pop(0)


def test_withdraw_preferences_removes_only_unsupported_generated_entries():
    payload = {
        "updated_at": "earlier",
        "summary": "stale summary",
        "preferences": [
            {"preference": "Prefers tea", "confidence": 0.8, "evidence_fact_ids": [7]},
            {"preference": "Prefers paper", "confidence": 0.7, "evidence_fact_ids": [7, 8]},
            {"preference": "Staff note", "confidence": 0.5},
        ],
    }
    cur = Cursor([(json.dumps(payload),), [(8, 8)]])
    assert preferences.withdraw_preferences(cur, tenant_id="test-tenant", fact_ids=[7]) == 1
    update = next(
        params for sql, params in cur.calls if sql.startswith("UPDATE agent_memory_blocks")
    )
    saved = json.loads(update[0])
    assert [p["preference"] for p in saved["preferences"]] == ["Prefers paper", "Staff note"]
    assert saved["preferences"][0]["evidence_fact_ids"] == [8]
    assert "tea" not in saved["summary"].lower()
    assert "paper" in saved["summary"].lower()
    assert cur.calls[0][1] == ("test-tenant", "preferences")
    assert "FOR UPDATE" in cur.calls[0][0]


def test_withdraw_preferences_leaves_manual_plain_text_untouched():
    cur = Cursor([("Operator-authored preferences",)])
    assert preferences.withdraw_preferences(cur, tenant_id="test-tenant", fact_ids=[7]) == 0
    assert not any(sql.startswith("UPDATE agent_memory_blocks") for sql, _ in cur.calls)


def test_withdraw_preferences_recovers_legacy_generated_json():
    payload = {
        "preferences": [
            {"preference": "Prefers tea", "confidence": 0.8, "evidence_fact_ids": [7]},
            {"preference": "Staff note", "confidence": 0.5},
        ]
    }
    cur = Cursor([("Earlier summary\n\n" + json.dumps(payload),)])
    assert preferences.withdraw_preferences(cur, tenant_id="test-tenant", fact_ids=[7]) == 1
    update = next(
        params for sql, params in cur.calls if sql.startswith("UPDATE agent_memory_blocks")
    )
    assert [p["preference"] for p in json.loads(update[0])["preferences"]] == ["Staff note"]


def test_withdrawal_keeps_unrelated_manual_confidence_shapes():
    manual = [
        {"preference": "Staff numeric text", "confidence": "0.5"},
        {"preference": "Staff unknown", "confidence": "unspecified"},
        {"preference": "Staff missing"},
        {"preference": "Staff overflow", "confidence": 10**400},
        {"preference": "Staff nonfinite", "confidence": "Infinity"},
    ]
    generated = {"preference": "Prefers paper", "confidence": 0.8, "evidence_fact_ids": [7]}
    cur = Cursor([(json.dumps({"preferences": [generated, *manual]}),)])
    assert preferences.withdraw_preferences(cur, tenant_id="example", fact_ids=[7]) == 1
    [saved] = [
        json.loads(params[0])
        for sql, params in cur.calls
        if sql.startswith("UPDATE agent_memory_blocks")
    ]
    assert saved["preferences"] == manual
    assert "Staff numeric text (conf=0.50)" in saved["summary"]
    assert "Staff unknown (conf=?)" in saved["summary"]
    assert "Staff missing (conf=?)" in saved["summary"]
    assert "Staff overflow (conf=?)" in saved["summary"]
    assert "Staff nonfinite (conf=?)" in saved["summary"]


def test_extraction_refuses_over_budget_block_without_changing_it(monkeypatch):
    candidate = {
        "id": 7,
        "fact_text": "Alice prefers tea",
        "category": "preference",
        "confidence": 0.9,
        "importance_score": 0.8,
        "source_type": "chat",
        "source_content": "source",
        "metadata": {},
        "entities": [],
        "origin": "user",
    }
    stable_row = tuple(
        candidate[key]
        for key in (
            "id",
            "fact_text",
            "category",
            "confidence",
            "importance_score",
            "source_type",
            "source_content",
            "metadata",
            "entities",
            "origin",
        )
    )
    old = json.dumps({"preferences": [{"preference": "Staff note", "confidence": 0.5}]})
    cur = Cursor([[stable_row], (old, 20, None)])

    @contextmanager
    def connection():
        class Conn:
            def cursor(self, **_kwargs):
                return cur

        yield Conn()

    monkeypatch.setattr(preferences, "get_connection", connection)
    monkeypatch.setattr("robothor.memory.block_budget.budget_mode", lambda: "enforce")
    assert preferences._publish_extracted_preferences(
        "test-tenant", [(candidate, "Prefers tea")]
    ) == (0, 0, 1)
    assert not any(sql.startswith("UPDATE agent_memory_blocks") for sql, _ in cur.calls)


def test_extraction_leaves_pruned_block_alone(monkeypatch):
    candidate = {
        "id": 7,
        "fact_text": "Alice prefers tea",
        "category": "preference",
        "confidence": 0.9,
        "importance_score": 0.8,
        "source_type": "chat",
        "source_content": "source",
        "metadata": {},
        "entities": [],
        "origin": "user",
    }
    stable_row = tuple(
        candidate[key]
        for key in (
            "id",
            "fact_text",
            "category",
            "confidence",
            "importance_score",
            "source_type",
            "source_content",
            "metadata",
            "entities",
            "origin",
        )
    )
    cur = Cursor([[stable_row], (json.dumps({"preferences": []}), 10000, datetime.now(UTC))])

    @contextmanager
    def connection():
        class Conn:
            def cursor(self, **_kwargs):
                return cur

        yield Conn()

    monkeypatch.setattr(preferences, "get_connection", connection)
    assert preferences._publish_extracted_preferences(
        "test-tenant", [(candidate, "Prefers tea")]
    ) == (0, 0, 1)
    assert not any(sql.startswith("INSERT INTO agent_memory_blocks") for sql, _ in cur.calls)


def test_generated_preference_writer_respects_benchmark_guard(monkeypatch):
    monkeypatch.setattr(
        "robothor.engine.run_context.benchmark_write_refused", lambda *_args, **_kwargs: True
    )

    def no_connection():
        raise AssertionError("benchmark write opened a connection")

    monkeypatch.setattr(preferences, "get_connection", no_connection)
    candidate = {"id": 7}
    assert preferences._publish_extracted_preferences(
        "test-tenant", [(candidate, "Prefers tea")]
    ) == (0, 0, 1)
    assert (
        preferences._publish_drift(
            "test-tenant", [("Prefers tea", (7,), "2026-01-01", [(8, "Stopped drinking tea")])]
        )
        == 0
    )


def test_drift_refuses_over_budget_block_without_losing_existing_content(monkeypatch):
    current = json.dumps(
        {
            "preferences": [
                {
                    "preference": "Prefers tea",
                    "evidence_fact_ids": [7],
                    "last_confirmed": "2026-01-01",
                    "confidence": 0.8,
                }
            ]
        }
    )
    cur = Cursor([[(8, "Stopped drinking tea")], (current, 20, None), [(7, 7)]])

    @contextmanager
    def connection():
        class Conn:
            def cursor(self, **_kwargs):
                return cur

        yield Conn()

    monkeypatch.setattr(preferences, "get_connection", connection)
    monkeypatch.setattr("robothor.memory.block_budget.budget_mode", lambda: "enforce")
    assert (
        preferences._publish_drift(
            "test-tenant", [("Prefers tea", (7,), "2026-01-01", [(8, "Stopped drinking tea")])]
        )
        == 0
    )
    assert not any(sql.startswith("UPDATE agent_memory_blocks") for sql, _ in cur.calls)


@pytest.mark.asyncio
async def test_extraction_drops_model_result_when_source_changes_before_publication(monkeypatch):
    candidate = {
        "id": 7,
        "fact_text": "Alice prefers tea",
        "category": "preference",
        "confidence": 0.9,
        "importance_score": 0.8,
    }
    read_cur = Cursor([None, [candidate]])
    publish_cur = Cursor([[]])  # Source was edited or forgotten while the model ran.
    cursors = iter((read_cur, publish_cur))

    @contextmanager
    def connection():
        class Conn:
            def cursor(self, **_kwargs):
                return next(cursors)

        yield Conn()

    saves = []
    monkeypatch.setattr(preferences, "get_connection", connection)
    monkeypatch.setattr(preferences, "_save_preferences", lambda *_args: saves.append(_args))
    monkeypatch.setattr(preferences, "_load_preferences", lambda _t: [])
    monkeypatch.setattr(
        preferences.generation,
        "generate",
        AsyncMock(return_value='{"applies":true,"preference":"Prefers tea"}'),
    )
    result = await preferences.extract_preferences_from_facts(tenant_id="test-tenant")
    assert result["new"] == 0
    assert result["skipped"] == 1
    assert not saves
    assert any("FOR SHARE" in sql for sql, _ in publish_cur.calls)


@pytest.mark.asyncio
async def test_extraction_reloads_locked_block_and_preserves_staff_entry(monkeypatch):
    candidate = {
        "id": 7,
        "fact_text": "Alice prefers tea",
        "category": "preference",
        "confidence": 0.9,
        "importance_score": 0.8,
        "source_type": "chat",
        "source_content": "source",
        "metadata": {},
        "entities": [],
        "origin": "user",
    }
    read_cur = Cursor([None, [candidate]])
    stable_row = tuple(
        candidate[key]
        for key in (
            "id",
            "fact_text",
            "category",
            "confidence",
            "importance_score",
            "source_type",
            "source_content",
            "metadata",
            "entities",
            "origin",
        )
    )
    locked_content = json.dumps(
        {
            "preferences": [{"preference": "Staff note", "confidence": 0.5}],
            "summary": "Staff note",
        }
    )
    publish_cur = Cursor([[stable_row], (locked_content, 10000, None)])
    cursors = iter((read_cur, publish_cur))

    @contextmanager
    def connection():
        class Conn:
            def cursor(self, **_kwargs):
                return next(cursors)

        yield Conn()

    monkeypatch.setattr(preferences, "get_connection", connection)
    monkeypatch.setattr(
        preferences.generation,
        "generate",
        AsyncMock(return_value='{"applies":true,"preference":"Prefers tea"}'),
    )
    result = await preferences.extract_preferences_from_facts(tenant_id="test-tenant")
    assert result["new"] == 1
    saved = json.loads(
        next(
            params[0]
            for sql, params in publish_cur.calls
            if sql.startswith("UPDATE agent_memory_blocks")
        )
    )
    assert {p["preference"] for p in saved["preferences"]} == {"Staff note", "Prefers tea"}
    assert "FOR SHARE" in publish_cur.calls[0][0]
    assert "FOR UPDATE" in publish_cur.calls[1][0]


@pytest.mark.asyncio
async def test_drift_does_not_restore_preference_removed_while_search_ran(monkeypatch):
    old = {
        "preference": "Prefers tea",
        "last_confirmed": "2026-01-01",
        "evidence_fact_ids": [7],
        "confidence": 0.8,
    }
    monkeypatch.setattr(preferences, "_load_preferences", lambda _t: [old.copy()])
    finding = {
        "id": 9,
        "kind": "fact",
        "fact_text": "Stopped drinking tea",
        "created_at": datetime.now(UTC),
        "similarity": 0.9,
    }
    monkeypatch.setattr("robothor.memory.facts.search_facts", AsyncMock(return_value=[finding]))
    cur = Cursor([[(9, "Stopped drinking tea")], (json.dumps({"preferences": []}), 10000, None)])

    @contextmanager
    def connection():
        class Conn:
            def cursor(self, **_kwargs):
                return cur

        yield Conn()

    saved = []
    monkeypatch.setattr(preferences, "get_connection", connection)
    monkeypatch.setattr(preferences, "_save_preferences", lambda *_args: saved.append(_args))
    result = await preferences.detect_drift("test-tenant")
    assert result == {"checked": 1, "marked_stale": 0}
    assert not saved
    assert not any(sql.startswith("UPDATE agent_memory_blocks") for sql, _ in cur.calls)


@pytest.mark.asyncio
async def test_extraction_publishes_off_the_event_loop(monkeypatch):
    candidate = {"id": 7, "fact_text": "Alice prefers tea", "importance_score": 0.8}
    cur = Cursor([None, [candidate]])

    @contextmanager
    def connection():
        class Conn:
            def cursor(self, **_kwargs):
                return cur

        yield Conn()

    loop_thread = threading.get_ident()
    publish_threads = []

    def publish(_tenant, _proposals):
        publish_threads.append(threading.get_ident())
        return 1, 0, 0

    monkeypatch.setattr(preferences, "get_connection", connection)
    monkeypatch.setattr(preferences, "_publish_extracted_preferences", publish)
    monkeypatch.setattr(
        preferences.generation,
        "generate",
        AsyncMock(return_value='{"applies":true,"preference":"Prefers tea"}'),
    )
    assert (await preferences.extract_preferences_from_facts(tenant_id="test-tenant"))["new"] == 1
    assert publish_threads and all(thread != loop_thread for thread in publish_threads)


@pytest.mark.asyncio
async def test_drift_publishes_off_the_event_loop(monkeypatch):
    old = {"preference": "Prefers tea", "last_confirmed": "2026-01-01", "evidence_fact_ids": [7]}
    monkeypatch.setattr(preferences, "_load_preferences", lambda _tenant: [old])
    finding = {
        "id": 9,
        "kind": "fact",
        "fact_text": "Stopped drinking tea",
        "created_at": datetime.now(UTC),
        "similarity": 0.9,
    }
    monkeypatch.setattr("robothor.memory.facts.search_facts", AsyncMock(return_value=[finding]))
    loop_thread = threading.get_ident()
    publish_threads = []

    def publish(_tenant, _updates):
        publish_threads.append(threading.get_ident())
        return 1

    monkeypatch.setattr(preferences, "_publish_drift", publish)
    assert (await preferences.detect_drift("test-tenant"))["marked_stale"] == 1
    assert publish_threads and all(thread != loop_thread for thread in publish_threads)


def test_withdrawal_rechecks_both_support_and_contradictions():
    manual = {"preference": "Keep the checklist", "stale": True}
    prefs = [
        {"preference": "Collect monthly", "stale": True, "stale_evidence_fact_ids": [7]},
        {
            "preference": "Collect early",
            "stale": True,
            "evidence_fact_ids": [8],
            "stale_evidence_fact_ids": [7, 9, 10],
        },
        manual,
    ]
    cur = Cursor([(json.dumps({"preferences": prefs}),), [(8, 8), (9, 9)]])
    assert preferences.withdraw_preferences(cur, tenant_id="example", fact_ids=[7]) == 0
    [content] = [
        json.loads(params[0])
        for sql, params in cur.calls
        if sql.startswith("UPDATE agent_memory_blocks")
    ]
    assert content["preferences"] == [
        {"preference": "Collect monthly"},
        {**prefs[1], "stale_evidence_fact_ids": [9]},
        manual,
    ]
    assert "Collect monthly [STALE]" not in content["summary"]
    assert "Collect early [STALE]" in content["summary"]


def test_withdrawing_a_citation_preserves_handwritten_prose_above_legacy_json():
    payload = {
        "preferences": [{"preference": "Old reminder", "evidence_fact_ids": [7]}],
        "notes": "Keep the existing notes too.",
    }
    prose = "Use the complete checklist.\nAsk before changing it."
    cur = Cursor([(prose + "\n\n" + json.dumps(payload),)])
    assert preferences.withdraw_preferences(cur, tenant_id="test-tenant", fact_ids=[7]) == 1
    stored = next(
        params[0] for sql, params in cur.calls if sql.startswith("UPDATE agent_memory_blocks")
    )
    saved = json.loads(stored)
    assert saved["preferences"] == [] and "Old reminder" not in stored
    assert saved["notes"] == payload["notes"]
    assert prose in saved.values()


def test_legacy_summary_never_returns_as_a_handwritten_note():
    prefs = [{"preference": "Use paper", "confidence": 0.65, "evidence_fact_ids": [7]}]
    combined = "# Preferences (1 tracked)\n- Use paper (conf=0.65)\n\n"
    cur = Cursor([(combined + json.dumps({"preferences": prefs}),)])
    assert preferences.withdraw_preferences(cur, tenant_id="test-tenant", fact_ids=[7]) == 1
    stored = next(
        params[0] for sql, params in cur.calls if sql.startswith("UPDATE agent_memory_blocks")
    )
    assert "Use paper" not in stored
    assert json.loads(stored)["preferences"] == []


@pytest.mark.parametrize("preamble", ["", "Keep the checklist.\n\n"])
def test_withdrawal_recognizes_the_historical_default_score(preamble):
    # The first writer printed missing confidence as 0.00.
    summary = "# Preferences (1 tracked)\n- Old reminder (conf=0.00)"
    entries = [{"preference": "Old reminder", "evidence_fact_ids": [7]}]
    block = preamble + summary + "\n\n" + json.dumps({"preferences": entries})
    cur = Cursor([(block,)])
    assert preferences.withdraw_preferences(cur, tenant_id="test-tenant", fact_ids=[7]) == 1
    stored = next(
        params[0] for sql, params in cur.calls if sql.startswith("UPDATE agent_memory_blocks")
    )
    assert "Old reminder" not in stored
    assert json.loads(stored).get("legacy_note", "") == preamble.rstrip()
