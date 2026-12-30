"""A failed attempted group gets one scheduled retry below the new-work threshold."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine import autodream
from robothor.memory import lifecycle

GROUP = [
    {"id": 1, "fact_text": "first"},
    {"id": 2, "fact_text": "second"},
]
HINT = [[1, "3/(1,1)"], [2, "3/(1,2)"]]


@pytest.mark.asyncio
async def test_only_a_failed_attempt_produces_a_group_hint():
    async def candidates(**kwargs):
        kwargs["versions_out"].update({1: "3/(1,1)", 2: "3/(1,2)"})
        return [GROUP]

    with (
        patch.object(lifecycle, "get_unconsolidated_count", return_value=3),
        patch.object(lifecycle, "find_consolidation_candidates", candidates),
        patch.object(
            lifecycle, "consolidate_facts", AsyncMock(return_value={"consolidated_text": ""})
        ),
        patch.object(lifecycle, "_mark_facts_consolidated", return_value=0),
    ):
        result = await lifecycle.run_intraday_consolidation(3, tenant_id="test-tenant")
    assert result["consolidation_failures"] == 1
    assert result["failed_group_hints"] == [HINT]


@pytest.mark.asyncio
async def test_two_new_inputs_still_skip_without_a_hint():
    with patch.object(lifecycle, "get_unconsolidated_count", return_value=2):
        result = await lifecycle.run_intraday_consolidation(3, tenant_id="test-tenant")
    assert result == {"skipped": True, "unconsolidated_count": 2, "threshold": 3}


@pytest.mark.asyncio
async def test_next_light_pass_consumes_failed_pair_once_without_a_second_normal_call():
    saved = []

    def take(_tenant):
        return saved.pop(0) if saved else []

    def remember(_tenant, hints):
        saved.append(hints)
        return True

    with (
        patch.object(
            autodream,
            "run_intraday_consolidation",
            AsyncMock(
                side_effect=[
                    {
                        "skipped": False,
                        "consolidation_groups": 1,
                        "consolidation_failures": 1,
                        "failed_group_hints": [HINT],
                    },
                    {"skipped": True, "unconsolidated_count": 2, "threshold": 3},
                    {"skipped": True, "unconsolidated_count": 2, "threshold": 3},
                ]
            ),
        ) as normal,
        patch.object(
            autodream,
            "retry_failed_consolidation",
            AsyncMock(
                return_value={
                    "consolidation_groups": 1,
                    "consolidation_failures": 0,
                    "consolidation_deferred": 0,
                }
            ),
        ) as retry,
        patch.object(autodream, "_take_failed_group_hints", side_effect=take),
        patch.object(autodream, "_remember_failed_group_hints", side_effect=remember),
        patch.object(autodream, "prune_low_quality_facts", AsyncMock(return_value={})),
        patch.object(autodream, "discover_cross_domain_insights", AsyncMock(return_value=[])),
    ):

        async def tick():
            result = {
                "facts_consolidated": 0,
                "consolidation_failures": 0,
                "consolidation_deferred": 0,
                "facts_pruned": 0,
                "insights_discovered": 0,
                "core_failures": 0,
            }
            await autodream._run_light_maintenance("test-tenant", result)
            return result

        first, second, third = await tick(), await tick(), await tick()
    assert first["facts_consolidated"] == 1
    assert first["consolidation_failures"] == 1
    assert second["facts_consolidated"] == 1
    assert third["facts_consolidated"] == 0
    assert normal.await_count == 3
    retry.assert_awaited_once_with([HINT], tenant_id="test-tenant")


@pytest.mark.asyncio
async def test_replaced_source_is_not_regenerated():
    with (
        patch.object(lifecycle, "_load_retry_group", return_value=None),
        patch.object(lifecycle, "consolidate_facts", AsyncMock()) as generate,
    ):
        result = await lifecycle.retry_failed_consolidation([HINT], tenant_id="test-tenant")
    assert result["consolidation_groups"] == 0
    generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_retry_does_not_create_another_hint():
    with (
        patch.object(lifecycle, "_load_retry_group", return_value=GROUP),
        patch.object(
            lifecycle, "consolidate_facts", AsyncMock(return_value={"consolidated_text": ""})
        ) as generate,
    ):
        result = await lifecycle.retry_failed_consolidation([HINT], tenant_id="test-tenant")
    assert result["consolidation_failures"] == 1
    assert "failed_group_hints" not in result
    generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_existing_hint_does_not_repeat_work_in_a_normal_pass():
    with (
        patch.object(
            autodream,
            "run_intraday_consolidation",
            AsyncMock(return_value={"skipped": False, "consolidation_groups": 1}),
        ),
        patch.object(autodream, "retry_failed_consolidation", AsyncMock()) as retry,
        patch.object(autodream, "_take_failed_group_hints", return_value=[HINT]),
        patch.object(autodream, "_remember_failed_group_hints") as remember,
        patch.object(autodream, "prune_low_quality_facts", AsyncMock(return_value={})),
        patch.object(autodream, "discover_cross_domain_insights", AsyncMock(return_value=[])),
    ):
        result = {
            "facts_consolidated": 0,
            "consolidation_failures": 0,
            "consolidation_deferred": 0,
            "facts_pruned": 0,
            "insights_discovered": 0,
            "core_failures": 0,
        }
        await autodream._run_light_maintenance("test-tenant", result)
    assert result["facts_consolidated"] == 1
    retry.assert_not_awaited()
    remember.assert_not_called()


def test_retry_hint_is_tenant_scoped_expiring_and_consumed_once():
    store = {}
    redis = MagicMock()

    def set_value(key, value, *, ex):
        assert ex == 24 * 3600
        store[key] = value
        return True

    def take_value(key):
        return store.pop(key, None)

    redis.set.side_effect = set_value
    redis.getdel.side_effect = take_value
    with patch("robothor.events.bus._get_redis", return_value=redis):
        autodream._remember_failed_group_hints("tenant-a", [HINT])
        assert autodream._take_failed_group_hints("tenant-b") == []
        assert autodream._take_failed_group_hints("tenant-a") == [HINT]
        assert autodream._take_failed_group_hints("tenant-a") == []


def test_retry_accepts_one_seed_plus_all_ten_examined_neighbors():
    hint = [[i, f"123/(1,{i})"] for i in range(1, 12)]
    rows = [
        {
            "id": fid,
            "retry_version": version,
            "scope_kind": "shared",
            "scope_id": None,
            "consolidated_at": None if fid == 1 else "examined",
        }
        for fid, version in hint
    ]
    with patch.object(lifecycle, "get_connection") as connect:
        cursor = connect.return_value.__enter__.return_value.cursor.return_value
        cursor.fetchall.return_value = list(reversed(rows))
        sources = lifecycle._load_retry_group(hint, "example")
        assert sources == [{k: v for k, v in row.items() if k != "retry_version"} for row in rows]
        assert lifecycle._load_retry_group([*hint, [12, "123/(1,12)"]], "example") is None
        cursor.execute.assert_called_once()


@pytest.mark.parametrize(
    "bad", [None, 0, {}, [[1, "first"], [1, "second"]], [["1", "x"], [2, "y"]]]
)
def test_invalid_hint_is_discarded_before_reading(bad):
    with patch.object(lifecycle, "get_connection") as connect:
        assert lifecycle._load_retry_group(bad, "example") is None
        connect.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 8])
async def test_a_discovery_pass_does_not_check_out_a_connection_per_seed(count):
    seeds = [
        {"id": i, "embedding": "[1]", "sweep_version": str(i), "retry_version": str(i)}
        for i in range(1, count + 1)
    ]
    cursor = MagicMock()
    cursor.fetchall.side_effect = [seeds, *([] for _ in seeds)]
    examined = {}
    with (
        patch.object(lifecycle, "get_connection") as connect,
        patch.object(lifecycle, "apply_hnsw_session") as tune,
    ):
        connect.return_value.__enter__.return_value.cursor.return_value = cursor
        groups = await lifecycle.find_consolidation_candidates(
            min_group_size=2, unconsolidated_only=True, unmatched=examined
        )
    assert groups == []
    assert examined == {r["id"]: str(r["id"]) for r in seeds}
    assert cursor.fetchall.call_count == count + 1
    assert connect.call_count <= (2 if count else 1)
    assert tune.call_count == int(bool(count))
