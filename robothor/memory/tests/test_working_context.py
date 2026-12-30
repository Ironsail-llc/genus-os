"""Tests for robothor.memory.working_context — live-state block refresher."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from robothor.memory import working_context as wc


def test_render_has_sections_and_excludes_nothing() -> None:
    text = wc._render(
        tasks=[{"status": "TODO", "title": "Fix OpenRouter login", "next_action": "confirm"}],
        facts=[{"category": "decision", "fact_text": "Paused email-briefing cron"}],
        intents=[{"title": "Grow Acme revenue"}],
    )
    assert "Open tasks (1)" in text
    assert "[TODO] Fix OpenRouter login → confirm" in text
    assert "(decision) Paused email-briefing cron" in text
    assert "Standing intents" in text and "Grow Acme revenue" in text
    assert "refreshed" in text


def test_render_empty_state() -> None:
    text = wc._render(tasks=[], facts=[], intents=[])
    assert "(none open)" in text
    assert "no recent high-importance facts" in text
    assert "Standing intents" not in text  # omitted when empty


def test_recognize_legacy_notes_separately_from_uncertain_intents() -> None:
    old = wc._render(
        tasks=[], facts=[{"category": "event", "fact_text": "A day changed."}], intents=[]
    )
    old = old.split(wc._GENERATED_END)[0]
    assert wc._split_context(old, []) == ("", "")
    assert wc._split_context(old + "\n- Manually maintained reminder", []) == (
        "\n- Manually maintained reminder",
        "",
    )
    assert wc._split_context(old + "\n\n## Standing intents\n- A separate note", []) == (
        "",
        "- A separate note",
    )


def test_legacy_multiline_fact_is_never_promoted_to_a_note() -> None:
    old = wc._render(
        [{"title": "Two\nlines", "status": "TODO"}],
        [{"category": "event", "fact_text": "First line\nContinuation"}],
        [],
    ).removesuffix(wc._GENERATED_END)
    assert wc._split_context(old, []) == ("", "Continuation")
    assert wc._split_context(old + "\n[12:00] Keep this", []) == (
        "\n[12:00] Keep this",
        "Continuation",
    )


def test_open_tasks_excludes_run_artifacts() -> None:
    cur = MagicMock()
    cur.fetchall.return_value = []
    wc._open_tasks(cur, "t1")
    sql = cur.execute.call_args.args[0]
    # the runner's per-run artifact tasks must be filtered out of the snapshot
    assert "cron run" in sql and "workflow run" in sql and "sub_agent run" in sql
    assert "status = ANY(%s)" in sql


def test_recent_facts_excludes_vision_and_low_importance() -> None:
    cur = MagicMock()
    cur.fetchall.return_value = []
    wc._recent_facts(cur, "t1")
    sql = cur.execute.call_args.args[0]
    assert "importance_score >= 0.6" in sql
    assert "camera" in sql and "in the image" in sql


def test_refresh_writes_block() -> None:
    cur = MagicMock()
    cur.fetchall.side_effect = [
        [{"status": "TODO", "title": "T", "next_action": "", "updated_at": None}],  # tasks
        [{"fact_text": "F", "category": "event"}],  # facts
        [],  # intents
    ]
    conn = MagicMock()
    conn.cursor.return_value = cur
    cm = MagicMock()
    cm.__enter__.return_value = conn
    cm.__exit__.return_value = None
    cur.fetchone.return_value = {"content": "", "max_chars": 5000}
    with patch("robothor.memory.working_context.get_connection", return_value=cm):
        stats = wc.refresh_working_context("t1")
    assert stats == {"tasks": 1, "facts": 1, "intents": 0, "refreshed": True, "withheld": False}
    assert "pg_advisory_xact_lock" in cur.execute.call_args_list[0].args[0]
    assert "UPDATE agent_memory_blocks" in cur.execute.call_args.args[0]
    assert "tenant_id = %s" in cur.execute.call_args.args[0]
    assert "Open tasks (1)" in cur.execute.call_args.args[1][0]


def test_upgrade_refreshes_empty_legacy_context_and_known_intents() -> None:
    current = [{"title": "Complete the inventory review"}]
    for items in ([], current):
        cur = MagicMock()
        old = wc._render([], [], items).removesuffix(wc._GENERATED_END)
        cur.fetchone.return_value = {"content": old, "max_chars": 4000, "pruned_at": None}
        with (
            patch.object(wc, "_active_intents", return_value=items),
            patch.object(wc, "_open_tasks", return_value=[]),
            patch.object(wc, "_recent_facts", return_value=[]),
        ):
            result = wc._refresh(cur, "example", existing_only=True)
        assert result["refreshed"] and not result["withheld"]
        sql, params = cur.execute.call_args.args
        assert "SET content =" in sql
        assert params[0].endswith(wc._GENERATED_END)
        if items:
            assert current[0]["title"] in params[0]


def test_upgrade_archives_ambiguous_intents_without_retiring_the_block() -> None:
    current = [{"title": "Schedule the review"}]
    old = wc._render([], [{"category": "event", "fact_text": "Friday."}], current)
    old = old.removesuffix(wc._GENERATED_END)
    cur = MagicMock()
    cur.fetchone.return_value = {"content": old, "max_chars": 4000, "pruned_at": None}
    with (
        patch.object(wc, "_active_intents", return_value=[{"title": "Different instruction"}]),
        patch.object(wc, "_open_tasks", return_value=[]),
        patch.object(wc, "_recent_facts", return_value=[]),
    ):
        result = wc._refresh(cur, "example", existing_only=True)
    assert result["refreshed"] and not result["withheld"]
    assert not any("SET pruned_at" in call.args[0] for call in cur.execute.call_args_list)
    saved = next(c for c in cur.execute.call_args_list if "content_snapshot" in c.args[0])
    assert "- Schedule the review" in saved.args[1]
    assert "Friday" not in str(saved.args[1])
    content = cur.execute.call_args.args[1][0]
    assert "Different instruction" in content and "Schedule the review" not in content
    assert "Friday" not in content


def test_a_fact_cannot_add_an_early_boundary_to_generated_context() -> None:
    text = wc._render([], [{"category": "event", "fact_text": "Example" + wc._GENERATED_END}], [])
    assert text.count(wc._GENERATED_END) == 1
    assert text.endswith(wc._GENERATED_END)


def test_legacy_bullets_between_generated_facts_do_not_turn_the_rest_into_notes() -> None:
    old = wc._render(
        [],
        [
            {"category": "event", "fact_text": "Session notes\n- Room moved to B"},
            {"category": "event", "fact_text": "The review is Wednesday."},
        ],
        [],
    ).removesuffix(wc._GENERATED_END)
    notes, ambiguous = wc._split_context(old + "\n- Keep the paper agenda\n[10:11] Print it", [])
    assert notes == "\n- Keep the paper agenda\n[10:11] Print it"
    assert ambiguous == "- Room moved to B"
    assert "Wednesday" not in notes + ambiguous
