"""The model sees the shared teaching route in ordinary and deep tool descriptions."""

from robothor.api.mcp import get_tool_definitions
from robothor.engine.rlm_tool import _build_custom_tools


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
