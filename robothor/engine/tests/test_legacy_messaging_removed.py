"""Regression tests verifying the retired legacy messaging and team tools stay removed.

Inter-agent collaboration now runs through the A2A protocol tools
(``a2a_discover``, ``a2a_delegate``, ``a2a_reply``, ``a2a_task_status``).
The legacy ``agent_messages`` mailbox tools and Redis ``TeamManager`` scratchpad
tools had zero production usage and are permanently retired, while
``robothor.engine.messaging.purge_old_messages`` remains available so daily
retention sweeps continue cleaning up any historical rows in ``agent_messages``.
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
from unittest.mock import MagicMock

import pytest

RETIRED_LEGACY_TOOLS = (
    "send_agent_message",
    "receive_agent_messages",
    "create_team",
    "team_scratchpad_write",
    "team_scratchpad_read",
)


def test_retired_legacy_tools_absent_from_engine_schemas():
    from robothor.engine.tools.schemas import get_engine_schemas

    schemas = get_engine_schemas()
    present = [name for name in RETIRED_LEGACY_TOOLS if name in schemas]
    assert present == [], f"Retired legacy tool schemas still present: {present}"


def test_retired_legacy_tools_absent_from_dispatch_handlers():
    from robothor.engine.tools.dispatch import _get_handlers

    handlers = _get_handlers()
    present = [name for name in RETIRED_LEGACY_TOOLS if name in handlers]
    assert present == [], f"Retired legacy tool handlers still registered: {present}"


def test_retired_legacy_tools_absent_from_registry_and_constants(sample_agent_config):
    from robothor.engine.tools.constants import MESSAGING_TOOLS, READONLY_TOOLS
    from robothor.engine.tools.handlers.benchmark import _BENCHMARK_EXCLUDED_TOOLS
    from robothor.engine.tools.registry import ToolRegistry

    retired = set(RETIRED_LEGACY_TOOLS)
    assert not (retired & MESSAGING_TOOLS), f"Still in MESSAGING_TOOLS: {retired & MESSAGING_TOOLS}"
    assert not (retired & READONLY_TOOLS), f"Still in READONLY_TOOLS: {retired & READONLY_TOOLS}"
    assert not (retired & _BENCHMARK_EXCLUDED_TOOLS), (
        f"Still in _BENCHMARK_EXCLUDED_TOOLS: {retired & _BENCHMARK_EXCLUDED_TOOLS}"
    )

    reg = ToolRegistry()
    cfg = dataclasses.replace(sample_agent_config, tools_allowed=list(RETIRED_LEGACY_TOOLS))
    names = set(reg.get_tool_names(cfg))
    assert not (retired & names), f"ToolRegistry still exposes retired tools: {retired & names}"


def test_daemon_does_not_initialize_legacy_messaging_or_teams():
    from robothor.engine import daemon

    src = inspect.getsource(daemon)
    assert "init_messenger" not in src
    assert "init_team_manager" not in src


@pytest.mark.parametrize(
    "module_name",
    [
        "robothor.engine.teams",
        "robothor.engine.tools.handlers.messaging",
    ],
)
def test_legacy_teams_and_messaging_handler_modules_removed(module_name: str):
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(module_name)


def test_messaging_module_retains_only_retention_purge(monkeypatch):
    from robothor.engine import messaging

    for removed_attr in ("AgentMessenger", "AgentMessage", "init_messenger", "get_messenger"):
        assert not hasattr(messaging, removed_attr), (
            f"Legacy attribute {removed_attr!r} still exported from robothor.engine.messaging"
        )

    conn = MagicMock()
    cur = MagicMock()
    cur.fetchall.return_value = [("agent-alpha", False), ("agent-beta", True)]
    conn.cursor.return_value = cur
    cm = MagicMock()
    cm.__enter__ = MagicMock(return_value=conn)
    cm.__exit__ = MagicMock(return_value=False)
    monkeypatch.setattr("robothor.db.connection.get_connection", lambda **_kw: cm)

    purged = messaging.purge_old_messages(delivered_days=7, undelivered_days=30)
    assert purged == 2
    sql, params = cur.execute.call_args[0]
    assert "DELETE FROM agent_messages" in sql
    assert params == (7, 30)
    conn.commit.assert_called_once()


def test_warmup_and_settings_have_no_legacy_messenger_or_team_ttl():
    from robothor.engine import warmup
    from robothor.settings.model import EngineSettings

    warmup_src = inspect.getsource(warmup)
    for forbidden in ("get_messenger", "AgentMessenger", "_build_unread_messages_section"):
        assert forbidden not in warmup_src, f"warmup.py still references {forbidden!r}"

    assert not hasattr(EngineSettings, "team_ttl_seconds")
    assert "ROBOTHOR_TEAM_TTL_SECONDS" not in inspect.getsource(EngineSettings)
