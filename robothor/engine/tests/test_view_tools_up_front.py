"""The tools that draw beside the chat are offered where there is a screen to draw on."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from robothor.engine.models import TriggerType
from robothor.engine.tests.test_org_remote_tools_discoverable import _advertised, _main

VIEWS = {"view_show", "view_update", "view_save"}
ALICE = "aaaaaaaa-0000-4000-8000-00000000000a"


async def _prepare(trigger: Any, actor: str | None, **manifest: Any) -> Any:
    from robothor.engine.tools.registry import ToolRegistry
    from robothor.engine.toolset_prep import prepare_toolset

    config = _main()
    for key, value in manifest.items():
        setattr(config, key, value)
    prep = "robothor.engine.toolset_prep"
    with (
        patch(f"{prep}._autonomy_active", AsyncMock(return_value=False)),
        patch(f"{prep}._load_adapters", AsyncMock(return_value=None)),
        patch(
            "robothor.engine.recent_tools.recent_tool_names", AsyncMock(return_value=frozenset())
        ),
    ):
        return await prepare_toolset(
            ToolRegistry(),
            config,
            agent_id="main",
            system_prompt="",
            readonly_mode=False,
            deep_plan=False,
            tenant_id="test-tenant",
            actor_id=actor,
            trigger_type=trigger,
        )


@pytest.mark.asyncio
async def test_a_signed_in_persons_dashboard_turn_can_draw_at_once() -> None:
    # An installed manifest names no view tool, and needs none.
    prepared = await _prepare(TriggerType.WEBCHAT, ALICE, tools_eager=[])
    assert _advertised(prepared) >= VIEWS
    # The rest of the family stays behind the search.
    assert {"view_list", "view_read"} <= set(prepared.reachable_names)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trigger", "actor"),
    [
        (TriggerType.CRON, ALICE),
        (TriggerType.WORKFLOW, None),
        (TriggerType.TELEGRAM, ALICE),
        (TriggerType.SLACK, ALICE),
        (TriggerType.CHANNEL, ALICE),
        (TriggerType.WEBCHAT, None),
        (TriggerType.WEBCHAT, "service:helper"),
        (None, ALICE),
    ],
)
async def test_nobody_else_pays_for_them(trigger: Any, actor: str | None) -> None:
    prepared = await _prepare(trigger, actor)
    assert not VIEWS & _advertised(prepared)
    assert set(prepared.reachable_names) >= VIEWS


@pytest.mark.asyncio
async def test_they_never_widen_what_an_agent_may_use() -> None:
    prepared = await _prepare(TriggerType.WEBCHAT, ALICE, tools_denied=["view_*"])
    assert not VIEWS & (_advertised(prepared) | set(prepared.reachable_names))


@pytest.mark.asyncio
async def test_they_cost_a_turn_little() -> None:
    def tokens(prepared: Any) -> int:  # as bench/turn counts them
        return len(json.dumps(prepared.tool_schemas)) // 4

    added = tokens(await _prepare(TriggerType.WEBCHAT, ALICE)) - tokens(
        await _prepare(TriggerType.TELEGRAM, ALICE)
    )
    print("view tools up front:", added, "tokens")
    assert 0 < added < 1500
