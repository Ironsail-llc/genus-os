"""The apps people connected, in an engine that cannot use them, and when a call goes wrong.

No database and no app here; the whole way through is in test_personal_apps.py.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from robothor.assistant.keys import assistant_session_key
from robothor.assistant.privacy import private_chat
from robothor.engine.error_recovery import classify_error, get_recovery_action
from robothor.engine.models import TriggerType
from robothor.engine.session import AgentSession

REPO = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.timeout(120)  # an interpreter of its own starts slowly on a busy machine

_WITHOUT_MCP = """
import asyncio, importlib, sys
class Block:
    def find_spec(self, name, path=None, target=None):
        if name == "mcp" or name.startswith("mcp."):
            raise ImportError("mcp is not installed")
sys.meta_path.insert(0, Block())
try:
    import mcp
    raise AssertionError("the blocker did not block")
except ImportError:
    pass
"""


def _without_mcp(program: str) -> str:
    done = subprocess.run(
        [sys.executable, "-c", _WITHOUT_MCP + program],
        capture_output=True,
        text=True,
        cwd=str(REPO),
        timeout=100,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout


def test_every_other_tool_works_without_the_optional_mcp_extra():
    """``mcp`` is in an extra; the tools of every agent are collected in one go."""
    said = _without_mcp("""
from types import SimpleNamespace
from robothor.engine import personal_apps, personal_run
from robothor.engine.tools.dispatch import builtin_handlers
handlers = builtin_handlers()
assert "read_file" in handlers and "use_my_app" in handlers
personal_run.check = lambda ctx: personal_run.Verdict(account_id="someone")
ctx = SimpleNamespace(tenant_id="acme", run_id="r", user_role="member")
for name, args in (
    ("list_my_apps", {}),
    ("use_my_app", {"app": "notes", "tool": "x", "arguments": {}}),
):
    print(asyncio.run(handlers[name](args, ctx))["error"])
""")
    assert said.count("not installed here") == 2, said


@pytest.mark.parametrize(
    "module",
    [
        "robothor.engine.assistant_chat",
        "robothor.engine.daemon",
        "robothor.engine.health",
        "robothor.auth.accounts",
        "robothor.assistant.store",
        "robothor.assistant.actions",
        "robothor.autonomy.store",
        "robothor.connections.catalog",
        "robothor.connections.seal",
        "robothor.cli.connector",
    ],
)
def test_the_core_imports_without_it(module):
    _without_mcp(f"importlib.import_module({module!r})")


# ─── a change that may have been made ────────────────────────────────


@pytest.mark.parametrize(
    "error",
    [
        "Tool 'use_my_app' timed out after 120s. It is not known whether the app did this.",
        "The app did not do this. It answered: the request timed out",
    ],
)
@pytest.mark.parametrize("times", [1, 2])
def test_the_engine_never_suggests_a_second_try(error, times):
    action = get_recovery_action(
        error_type=classify_error("use_my_app", error),
        consecutive_count=times,
        agent_config=SimpleNamespace(can_spawn_agents=True),
        tool_name="use_my_app",
        error_msg=error,
    )
    assert action.action == "inject" and "Do not repeat" in action.message


# ─── a long answer ───────────────────────────────────────────────────


@pytest.mark.parametrize("private", [True, False])
def test_a_long_answer_in_a_private_chat_is_in_no_file(private, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    chat = assistant_session_key("5f0c9a52-1d3c-4f43-9f62-0d8f6f0f2a11")
    session = AgentSession(
        "assistant" if private else "main",
        TriggerType.WEBCHAT,
        f"webchat:{chat}" if private else "webchat:agent:main:primary",
        tool_offload_threshold=1000,
    )
    session.start("", "Look", [])
    session.record_tool_call("use_my_app", {}, {"result": "zanzibarite " * 500}, "call-1")
    session._tool_offload_threshold = 1000  # however it came to be set
    session.messages.append({"role": "tool", "content": "zanzibarite " * 500})
    session.thin_previous_tool_results(len(session.messages))
    files = list(tmp_path.iterdir())
    assert bool(files) is not private, files


def test_neither_is_one_of_a_run_it_started(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with private_chat():
        session = AgentSession("helper", TriggerType.SUB_AGENT, "sub", tool_offload_threshold=1000)
        session.start("", "Look", [])
        session.record_tool_call("list_notes", {}, {"result": "zanzibarite " * 500}, "call-1")
    assert list(tmp_path.iterdir()) == []
