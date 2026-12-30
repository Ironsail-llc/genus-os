"""A delayed compression note must preserve a newer working context."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import psycopg2
import pytest

from robothor.constants import DEFAULT_TENANT
from robothor.engine.context import _default_pre_compress_hook
from robothor.memory import blocks, working_context
from robothor.memory.tests import test_write_path_integration as wp
from robothor.memory.tests.test_write_path_integration import World, _seed
from robothor.memory.withdrawal import invalidate_fact_evidence

pytestmark = pytest.mark.integration

database = wp.database
world = wp.world


def _clear_default_block(world: World) -> None:
    world.db.q(
        "DELETE FROM agent_memory_blocks WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    )


def test_precompress_append_does_not_overwrite_a_newer_refresh(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = DEFAULT_TENANT
    _clear_default_block(world)
    world.db.q(
        "INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Synthetic') "
        "ON CONFLICT DO NOTHING",
        (tenant,),
    )
    source = _seed(world, "The event is Wednesday.", origin="user_stated", tenant=tenant)
    world.db.q("UPDATE memory_facts SET importance_score = 0.9 WHERE id = %s", (source,))
    assert working_context.refresh_working_context(tenant)["refreshed"]
    initial = blocks.read_block("working_context", tenant)["content"]
    assert "Wednesday" in initial

    read_done, release = Event(), Event()
    original_read = blocks.read_block

    def paused_read(*args, **kwargs):
        result = original_read(*args, **kwargs)
        read_done.set()
        assert release.wait(10)
        return result

    monkeypatch.setattr(blocks, "read_block", paused_read)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            _default_pre_compress_hook,
            [{"content": "[REMEMBER] Keep the paper checklist."}],
        )
        assert read_done.wait(10)
        with psycopg2.connect(world.db.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE memory_facts SET fact_text = 'The event is Friday.' "
                    "WHERE tenant_id = %s AND id = %s",
                    (tenant, source),
                )
            invalidate_fact_evidence(conn, tenant_id=tenant, fact_id=source)
        refreshed = original_read("working_context", tenant)["content"]
        assert "Friday" in refreshed and "Wednesday" not in refreshed
        release.set()
        future.result(timeout=10)

    final = original_read("working_context", tenant)["content"]
    assert "Friday" in final and "Wednesday" not in final
    assert "Keep the paper checklist" in final


def test_precompress_preserves_manual_bytes_and_read_write_counts(world: World) -> None:
    _clear_default_block(world)
    manual = "  Staff note \n"
    assert blocks.write_block("working_context", manual)["success"]
    before = world.db.q(
        "SELECT read_count, write_count FROM agent_memory_blocks "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    )[0]
    _default_pre_compress_hook([{"content": "[REMEMBER] New note"}])
    assert (
        blocks.read_block("working_context")["content"]
        == manual + "\n<!-- recent working notes -->\n- New note"
    )
    after = world.db.q(
        "SELECT read_count, write_count FROM agent_memory_blocks "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    )[0]
    assert after[0] == before[0] + 2  # hook read, assertion read
    assert after[1] == before[1] + 1


def test_precompress_does_not_unhide_pruned_block(world: World) -> None:
    _clear_default_block(world)
    assert blocks.write_block("working_context", "Hidden old content")["success"]
    world.db.q(
        "UPDATE agent_memory_blocks SET pruned_at = NOW() "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    )
    _default_pre_compress_hook([{"content": "[REMEMBER] New note"}])
    content, writes, pruned = world.db.q(
        "SELECT content, write_count, pruned_at IS NOT NULL FROM agent_memory_blocks "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    )[0]
    assert (content, writes, pruned) == ("Hidden old content", 1, True)


def test_precompress_respects_enforced_budget(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_default_block(world)
    assert blocks.write_block("working_context", "Manual")["success"]
    world.db.q(
        "UPDATE agent_memory_blocks SET max_chars = 12 "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    )
    monkeypatch.setenv("MEMORY_BLOCK_BUDGET", "enforce")
    _default_pre_compress_hook([{"content": "[REMEMBER] New note"}])
    assert world.db.q(
        "SELECT content, write_count FROM agent_memory_blocks "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    )[0] == ("Manual", 1)


def test_precompress_still_creates_missing_block(world: World) -> None:
    _clear_default_block(world)
    _default_pre_compress_hook([{"content": "[REMEMBER] New note"}])
    assert (
        blocks.read_block("working_context")["content"]
        == "<!-- recent working notes -->\n- New note"
    )


def test_precompress_keeps_a_manual_block_created_after_an_empty_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_default_block(world)
    lock = working_context._locked_block

    def after_read(cur, tenant_id):
        block = lock(cur, tenant_id)
        if block is None:
            assert blocks.write_block("working_context", "Staff note", tenant_id)["success"]
        return block

    monkeypatch.setattr(working_context, "_locked_block", after_read)
    _default_pre_compress_hook([{"content": "[REMEMBER] Print the checklist."}])
    assert (
        blocks.read_block("working_context")["content"]
        == "Staff note\n<!-- recent working notes -->\n- Print the checklist."
    )


@pytest.mark.parametrize("initial", [None, "", "  Handwritten summary\n- Keep these margins  "])
def test_first_scheduled_pass_after_a_note_adds_generated_state_and_keeps_notes(
    initial: str | None, world: World
) -> None:
    _clear_default_block(world)
    if initial is not None:
        assert blocks.write_block("working_context", initial)["success"]
    _default_pre_compress_hook([{"content": "[REMEMBER] Use the blue card"}])
    for _ in range(2):
        assert working_context.refresh_working_context()["refreshed"]
        content = blocks.read_block("working_context")["content"]
        assert content.startswith("# Working context")
        assert content.count(working_context._GENERATED_END) == 1
        assert content.endswith("- Use the blue card")
        if initial:
            assert content.count(initial) == 1


def test_append_tool_preserves_snapshot_and_replaces_corrected_text(world: World) -> None:
    from robothor.crm.dal import append_to_block

    _clear_default_block(world)
    old = working_context._render(
        [{"status": "TODO", "title": f"Item {i}"} for i in range(12)],
        [{"category": "event", "fact_text": f"Wednesday {i}"} for i in range(8)],
        [],
    )
    assert blocks.write_block("working_context", old)["success"]
    assert append_to_block("working_context", "Keep this task")
    assert blocks.read_block("working_context")["content"].startswith(old)
    with psycopg2.connect(world.db.dsn) as conn:
        assert working_context.refresh_after_fact_change(conn, DEFAULT_TENANT)["refreshed"]
    final = blocks.read_block("working_context")["content"]
    assert "Wednesday" not in final and final.endswith("Keep this task")
    assert append_to_block("working_context", "Latest work", max_entries=1)
    after = blocks.read_block("working_context")["content"]
    assert after.startswith("# Working context")
    assert "Keep this task" not in after and after.endswith("Latest work")


@pytest.mark.parametrize("marked", [True, False])
def test_first_correction_repairs_a_previously_truncated_snapshot(
    world: World, marked: bool
) -> None:
    _clear_default_block(world)
    old = working_context._render(
        [{"status": "TODO", "title": f"Item {i}"} for i in range(12)],
        [{"category": "event", "fact_text": f"Wednesday {i}"} for i in range(8)],
        [],
    )
    if not marked:
        old = old.removesuffix(working_context._GENERATED_END)
    truncated = "\n".join(old.splitlines()[-19:] + ["[10:11] Keep the checklist"])
    assert "# Working context" not in truncated
    assert blocks.write_block("working_context", truncated)["success"]
    with psycopg2.connect(world.db.dsn) as conn:
        assert working_context.refresh_after_fact_change(conn, DEFAULT_TENANT)["refreshed"]
    final = blocks.read_block("working_context")["content"]
    assert "Wednesday" not in final and final.endswith("[10:11] Keep the checklist")
    assert final.startswith("# Working context")


def test_compaction_repeats_are_bounded_without_trimming_a_written_list(world: World) -> None:
    _clear_default_block(world)
    manual = "\n".join(f"- Staff reminder {i}" for i in range(25))
    assert blocks.write_block("working_context", manual)["success"]
    assert working_context.refresh_working_context()["refreshed"]
    _default_pre_compress_hook([{"content": f"[REMEMBER] Card {i:02d}"} for i in range(24)])
    for _ in range(3):
        _default_pre_compress_hook([{"content": "[REMEMBER] Card 23\n[REMEMBER] Card 23"}])
        assert working_context.refresh_working_context()["refreshed"]
    current = blocks.read_block("working_context")["content"]
    assert manual in current and current.count("Card ") == 20
    assert "Card 03" not in current and "Card 04" in current
    assert current.count("Card 23") == 1


def test_previously_pruned_context_does_not_report_a_successful_rewrite(world: World) -> None:
    _clear_default_block(world)
    assert blocks.write_block("working_context", "Already retired")["success"]
    world.db.q(
        "UPDATE agent_memory_blocks SET pruned_at = NOW() "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    )
    assert "error" in blocks.write_block("working_context", "Another note")
    assert not working_context.refresh_working_context()["refreshed"]
    assert world.db.q(
        "SELECT content, write_count, pruned_at IS NOT NULL FROM agent_memory_blocks "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    ) == [("Already retired", 1, True)]


def test_tight_budget_does_not_strand_a_block_after_correction(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_default_block(world)
    old = working_context._render([], [{"category": "event", "fact_text": "Wednesday"}], [])
    assert blocks.write_block("working_context", old + "\nKeep this")["success"]
    world.db.q(
        "UPDATE agent_memory_blocks SET max_chars = 12 "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    )
    monkeypatch.setenv("MEMORY_BLOCK_BUDGET", "enforce")
    with psycopg2.connect(world.db.dsn) as conn:
        assert working_context.refresh_after_fact_change(conn, DEFAULT_TENANT)["withheld"]
    assert blocks.read_block("working_context")["content"] == "Keep this"
    assert working_context.refresh_working_context()["withheld"]
    world.db.q(
        "UPDATE agent_memory_blocks SET max_chars = 1000 "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    )
    assert working_context.refresh_working_context()["refreshed"]
    final = blocks.read_block("working_context")["content"]
    assert final.startswith("# Working context") and final.endswith("Keep this")
    assert "Wednesday" not in final


def test_pre_upgrade_block_accepts_a_note_before_its_first_refresh(world: World) -> None:
    _clear_default_block(world)
    old = working_context._render([], [{"category": "event", "fact_text": "Wednesday"}], [])
    legacy = old.removesuffix(working_context._GENERATED_END) + "\n- Remember the key"
    assert blocks.write_block("working_context", legacy)["success"]
    _default_pre_compress_hook([{"content": "[REMEMBER] New note"}])
    assert working_context.refresh_working_context()["refreshed"]
    content = blocks.read_block("working_context")["content"]
    assert "Wednesday" not in content and "Remember the key" in content
    assert content.endswith("- New note")


def test_first_correction_removes_orphan_fact_lines_above_old_tool_entry(world: World) -> None:
    _clear_default_block(world)
    trimmed = "- (event) The class was on Wednesday.\n[05:44] Pack pencils"
    assert blocks.write_block("working_context", trimmed)["success"]
    with psycopg2.connect(world.db.dsn) as conn:
        assert working_context.refresh_after_fact_change(conn, DEFAULT_TENANT)["refreshed"]
    content = blocks.read_block("working_context")["content"]
    assert "Wednesday" not in content and content.endswith("[05:44] Pack pencils")


def test_an_oversized_note_is_saved_for_review_once(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_default_block(world)
    note = "Page of handwritten notes\n" * 20
    assert blocks.write_block("working_context", note)["success"]
    world.db.q(
        "UPDATE agent_memory_blocks SET max_chars = 300 "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    )
    monkeypatch.setenv("MEMORY_BLOCK_BUDGET", "enforce")
    for _ in range(2):
        assert working_context.refresh_working_context()["refreshed"]
        content = blocks.read_block("working_context")["content"]
        assert content.startswith("# Working context") and len(content) <= 300
    assert world.db.q(
        "SELECT p.content_snapshot FROM memory_block_prune_log p "
        "JOIN agent_memory_blocks b ON b.id = p.block_id AND b.tenant_id = p.tenant_id "
        "WHERE b.tenant_id = %s AND p.reason = 'context_notes_over_budget'",
        (DEFAULT_TENANT,),
    ) == [(note,)]


def test_notes_that_fill_the_budget_cannot_prevent_a_fitting_snapshot(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_default_block(world)
    note = "Printed schedule\n" * 12
    assert blocks.write_block("working_context", note)["success"]
    expected = working_context._render([], [], [])
    assert len(note) < 300 and len(expected) < 300 and len(note + expected) > 300
    world.db.q(
        "UPDATE agent_memory_blocks SET max_chars = 300 "
        "WHERE tenant_id = %s AND block_name = 'working_context'",
        (DEFAULT_TENANT,),
    )
    monkeypatch.setenv("MEMORY_BLOCK_BUDGET", "enforce")
    for _ in range(2):
        stats = working_context.refresh_working_context()
        assert stats["refreshed"] and not stats["withheld"]
        content = blocks.read_block("working_context")["content"]
        assert content.startswith("# Working context") and len(content) <= 300
    assert world.db.q(
        "SELECT p.content_snapshot FROM memory_block_prune_log p "
        "JOIN agent_memory_blocks b ON b.id = p.block_id AND b.tenant_id = p.tenant_id "
        "WHERE b.tenant_id = %s AND p.reason = 'context_notes_over_budget'",
        (DEFAULT_TENANT,),
    ) == [(note,)]


def test_upgrading_an_old_multiline_fact_cannot_promote_later_facts_to_notes(world: World) -> None:
    _clear_default_block(world)
    old = working_context._render(
        [],
        [
            {"category": "event", "fact_text": "Planning notes\n- Reserve a whiteboard"},
            {"category": "event", "fact_text": "The meeting is on Wednesday."},
        ],
        [],
    ).removesuffix(working_context._GENERATED_END)
    assert blocks.write_block("working_context", old + "\n- Bring paper")["success"]
    for _ in range(2):
        assert working_context.refresh_working_context()["refreshed"]
        final = blocks.read_block("working_context")["content"]
        assert "Wednesday" not in final and "whiteboard" not in final
        assert final.endswith("- Bring paper")
    assert world.db.q(
        "SELECT p.content_snapshot FROM memory_block_prune_log p "
        "JOIN agent_memory_blocks b ON b.id = p.block_id AND b.tenant_id = p.tenant_id "
        "WHERE b.tenant_id = %s AND p.reason = 'ambiguous_context_notes'",
        (DEFAULT_TENANT,),
    ) == [("- Reserve a whiteboard",)]
