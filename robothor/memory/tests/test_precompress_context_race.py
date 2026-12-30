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
    assert blocks.read_block("working_context")["content"] == manual + "\n- New note"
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
    assert blocks.read_block("working_context")["content"] == "- New note"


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
    assert blocks.read_block("working_context")["content"] == "Staff note\n- Print the checklist."
