"""The correction tools through the engine's whole dispatch, on the real schema.

``test_operator_instructions_tools.py`` calls the handlers over fake rows. Here
the role rows, the access rule, the file and the audit row are the real ones.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from robothor.engine import operator_instructions, permissions
from robothor.engine.models import TriggerType
from robothor.engine.tests.test_operator_access_db import (  # noqa: F401 - fixtures
    _account,
    ask,
    tenant,
)
from robothor.engine.tests.test_operator_instructions import workspace  # noqa: F401 - fixture
from robothor.engine.tools.constants import OPERATOR_ACCESS_TOOLS
from robothor.engine.tools.registry import ToolRegistry

pytestmark = pytest.mark.integration

AGENT = "example-agent"
READ, UPDATE, RESTORE = (
    "read_agent_instructions",
    "update_agent_instructions",
    "restore_agent_instructions",
)


@pytest.fixture(autouse=True)
def audited(db_conn: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Audit rows land in the test's own transaction, as they are written."""
    from robothor.audit import logger

    class Connection:
        def __getattr__(self, name: str) -> Any:
            return getattr(db_conn, name)

        def commit(self) -> None:
            return None

    monkeypatch.setattr(logger, "_conn_factory", Connection)
    monkeypatch.setattr(logger, "_release_connection", lambda _conn: None)
    writer = SimpleNamespace(submit=lambda fn, *args, **kwargs: fn(*args, **kwargs))
    monkeypatch.setattr("robothor.engine.event_writer.get_event_writer", lambda: writer)
    permissions.invalidate_permission_cache()
    yield
    permissions.invalidate_permission_cache()


def _dispatch(ctx: Any, tool: str, **args: Any) -> dict[str, Any]:
    answer: dict[str, Any] = asyncio.run(
        ToolRegistry().execute(tool, {"agent_id": AGENT, **args}, **ctx.call_kwargs())
    )
    return answer


def test_an_admins_correction_is_saved_named_audited_and_undone(
    db_cursor,
    tenant,  # noqa: F811
    ask,  # noqa: F811
    workspace,  # noqa: F811
):
    alice = _account(db_cursor, tenant, "Alice")
    ctx = ask("webchat", alice, TriggerType.WEBCHAT)

    for text in ("First rule.", "Second rule."):
        stamp = _dispatch(ctx, READ)["read_stamp"]
        saved = _dispatch(ctx, UPDATE, text=text, reason="It was wrong.", read_stamp=stamp)
        assert "error" not in saved
        assert operator_instructions.read_operator(AGENT) == text

    read = _dispatch(ctx, READ)
    assert read["saved_by"] == "Alice"
    first = read["earlier_versions"][0]
    assert (first["saved_by"], first["characters"]) == ("Alice", len("First rule."))
    restored = _dispatch(ctx, RESTORE, version=first["version"], read_stamp=read["read_stamp"])
    assert restored["text"] == "First rule."
    assert operator_instructions.read_operator(AGENT) == "First rule."

    db_cursor.execute(
        "SELECT actor, user_id, action, category, status, details FROM audit_log "
        "WHERE tenant_id = %s AND event_type = 'helm.agent_manifest.operator_instructions' "
        "ORDER BY id",
        (tenant,),
    )
    rows = db_cursor.fetchall()
    assert [row["details"]["chars"] for row in rows] == [11, 12, 11]
    assert {(r["actor"], r["user_id"], r["action"], r["category"], r["status"]) for r in rows} == {
        (alice, alice, AGENT, "agent", "ok")
    }
    assert "rule" not in str(rows)


@pytest.mark.parametrize("role", ["member", "user", "service"])
def test_every_other_role_is_stopped_before_the_tool(
    db_cursor,
    tenant,  # noqa: F811
    ask,  # noqa: F811
    workspace,  # noqa: F811
    role,
):
    """The rows of migration 199, for every tool of the set: a tool added to it
    needs its own."""
    alice = _account(db_cursor, tenant, "Alice")
    ctx = replace(ask("webchat", alice, TriggerType.WEBCHAT), user_role=role)

    answers = {tool: _dispatch(ctx, tool, text="x", reason="x") for tool in OPERATOR_ACCESS_TOOLS}

    assert {tool: answer.get("gate_name") for tool, answer in answers.items()} == dict.fromkeys(
        OPERATOR_ACCESS_TOOLS, "rbac"
    )
    assert not operator_instructions.operator_path(AGENT).exists()


def test_a_personal_exception_for_a_member_does_not_open_them(
    db_cursor,
    tenant,  # noqa: F811
    ask,  # noqa: F811
    workspace,  # noqa: F811
):
    """An admin can let one person past the role check for a tool; who may
    change an agent is still an owner or admin."""
    carol = _account(db_cursor, tenant, "Carol", role="member")
    db_cursor.execute(
        "INSERT INTO user_permissions (tenant_id, user_id, tool_pattern, access) "
        "VALUES (%s, %s, '*_agent_instructions', 'allow')",
        (tenant, carol),
    )
    ctx = ask("webchat", carol, TriggerType.WEBCHAT)

    answers = [_dispatch(ctx, tool, text="x", reason="x") for tool in (READ, UPDATE, RESTORE)]

    assert [answer["gate_name"] for answer in answers] == ["operator_access"] * 3
    assert not operator_instructions.operator_path(AGENT).exists()
