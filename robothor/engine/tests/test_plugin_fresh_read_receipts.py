"""A mixed tool's opted-in reads do not replay stale acknowledged results."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from robothor.engine.runtime import effect_tools, effects
from robothor.engine.runtime.contracts import ExecutionContext


class _Cursor:
    def __init__(self, previous):
        self.previous = previous
        self.answer = None
        self.receipt_query = ""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=None):
        if "SELECT * FROM agent_runtime_effects" in sql:
            self.receipt_query = sql
            fresh = "NOT %s" in sql and params[-1]
            self.answer = (
                None
                if fresh
                and self.previous["resolution"]["source"] == "tool_response"
                and self.previous["state"] == "finished"
                else self.previous
            )
        elif "SELECT id,tool_name,target" in sql:
            self.answer = None
        elif "INSERT INTO agent_runtime_effects" in sql:
            self.answer = {"id": params[0], "state": "prepared"}

    def fetchone(self):
        return self.answer


class _Connection:
    def __init__(self, cursor):
        self._cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self, **_):
        return self._cursor


@pytest.mark.parametrize(
    ("action", "source", "state", "new_attempt"),
    [
        ("read", "tool_response", "finished", True),
        ("list", "tool_response", "finished", True),
        ("save", "tool_response", "finished", False),
        ("READ", "tool_response", "finished", False),
        (None, "tool_response", "finished", False),
        ("read", "operator", "finished", False),
        ("read", "verification", "confirmed", False),
    ],
)
def test_begin_preserves_authoritative_receipts_and_refreshes_only_opted_actions(
    monkeypatch, action, source, state, new_attempt
):
    previous = {"id": "previous", "state": state, "resolution": {"source": source}}
    cur = _Cursor(previous)
    monkeypatch.setattr(effects, "get_connection", lambda: _Connection(cur))
    monkeypatch.setattr(effects, "tenant_scope", lambda _: nullcontext())
    monkeypatch.setattr(effects, "_lock", lambda *_: None)
    monkeypatch.setattr(
        effect_tools, "fresh_read_actions", lambda: {"example_tool": frozenset({"read", "list"})}
    )
    args = {"action": action}
    row = effects.begin(
        ExecutionContext("test-tenant", "operator", "request"), "run", "main", "example_tool", args
    )
    assert (row["state"] == "prepared") is new_attempt
    assert "state='confirmed'" in cur.receipt_query
    assert "operator" in cur.receipt_query


@pytest.mark.parametrize("args", [{}, {"action": ["read"]}, ["read"], None])
def test_malformed_call_cannot_claim_fresh_read(monkeypatch, args):
    previous = {"id": "previous", "state": "finished", "resolution": {"source": "tool_response"}}
    cur = _Cursor(previous)
    monkeypatch.setattr(effects, "get_connection", lambda: _Connection(cur))
    monkeypatch.setattr(effects, "tenant_scope", lambda _: nullcontext())
    monkeypatch.setattr(effects, "_lock", lambda *_: None)
    monkeypatch.setattr(
        effect_tools, "fresh_read_actions", lambda: {"example_tool": frozenset({"read"})}
    )
    row = effects.begin(
        ExecutionContext("test-tenant", "operator", "request"), "run", "main", "example_tool", args
    )
    assert row == previous


def test_reload_replaces_fresh_read_metadata(monkeypatch):
    from robothor.plugins import loader

    generations = [10]
    loaded = [SimpleNamespace(fresh_read_actions={"example_tool": frozenset({"read"})})]
    monkeypatch.setattr(loader, "generation", lambda: generations[0])
    monkeypatch.setattr("robothor.plugins.load_plugins", lambda **_: loaded[0])
    monkeypatch.setattr("robothor.engine.tools.dispatch.builtin_handlers", lambda: {})
    assert effect_tools.fresh_read_actions()["example_tool"] == frozenset({"read"})
    generations[0] += 1
    loaded[0] = SimpleNamespace(fresh_read_actions={"example_tool": frozenset({"list"})})
    assert effect_tools.fresh_read_actions()["example_tool"] == frozenset({"list"})
