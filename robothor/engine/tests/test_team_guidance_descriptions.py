"""The model sees the shared teaching route in ordinary and deep tool descriptions."""

from unittest.mock import AsyncMock, patch

import pytest

from robothor.api.mcp import get_tool_definitions, handle_tool_call
from robothor.engine import services
from robothor.engine.rlm_tool import _build_custom_tools
from robothor.knowledge import team


def test_ordinary_memory_tool_names_shared_teaching_and_its_boundary() -> None:
    tool = next(item for item in get_tool_definitions() if item["name"] == "search_memory")
    description = tool["description"].lower()
    assert "shared team guidance" in description
    assert "staff-only" in description and "excluded" in description


def test_deep_memory_tool_names_shared_teaching_and_its_boundary() -> None:
    tool = _build_custom_tools("/synthetic", tenant_id="test-tenant")["search_memory"]
    description = tool["description"].lower()
    assert "shared team guidance" in description
    assert "staff-only" in description and "excluded" in description


@pytest.mark.asyncio
async def test_mcp_search_memory_returns_shared_team_guidance() -> None:
    shared_item = {
        "id": "tk-1",
        "version": 2,
        "title": "Holiday Shipping",
        "body": "Hold non-urgent orders during winter closures.",
    }
    with (
        patch("robothor.api.mcp._session_tenant", AsyncMock(return_value="tenant-a")),
        patch("robothor.memory.facts.search_facts", AsyncMock(return_value=[])),
        patch.object(services, "get_service", return_value=team.team_knowledge),
        patch.object(team, "search_team_knowledge", return_value=[shared_item]) as search_mock,
    ):
        result = await handle_tool_call("search_memory", {"query": "winter shipment rules"})

    search_mock.assert_called_once_with(
        tenant_id="tenant-a", query="winter shipment rules", limit=1, purpose="guidance"
    )
    assert len(result["results"]) == 1
    first = result["results"][0]
    assert first["source"] == "team_knowledge"
    assert first["knowledge_id"] == "tk-1"
    assert first["version"] == 2
    assert "Hold non-urgent orders during winter closures." in first["fact"]
