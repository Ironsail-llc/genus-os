"""Only a plugin's own mixed tools may opt exact read actions out of receipt replay."""

import pytest

from robothor.plugins.loader import load_plugins


class _ToolsEP:
    group = "genus.tools"
    name = "example"
    value = "example:PLUGIN"
    dist = None

    def __init__(self, payload):
        self.payload = payload

    def load(self):
        return self.payload


def _load(declaration, *, read_only=None):
    payload = {
        "genus_contract_version": "1.0",
        "handlers": {"example_tool": lambda args, ctx=None: {}},
        "fresh_read_actions": declaration,
    }
    if read_only is not None:
        payload["read_only"] = read_only
    return load_plugins(entry_points=[_ToolsEP(payload)], reserved_names={"core_tool"})


def test_plugin_declares_only_its_exact_mixed_read_actions():
    result = _load({"example_tool": ["list", "read"]})
    assert not result.failures
    assert result.fresh_read_actions == {"example_tool": frozenset({"list", "read"})}
    assert not result.read_only
    assert "example_tool" in result.tools


@pytest.mark.parametrize(
    "declaration",
    [
        {"foreign_tool": ["read"]},
        {"core_tool": ["read"]},
        {"example_tool": []},
        {"example_tool": "read"},
        {"example_tool": ["read", "read"]},
        {"example_tool": ["Read"]},
        {"example_tool": ["write"]},
        {"example_tool": [1]},
        {"example_tool": {"read": True}},
        {"example_tool": ["read"], "foreign_tool": ["list"]},
        ["example_tool"],
        None,
    ],
)
def test_malformed_or_foreign_declaration_refuses_entire_plugin(declaration):
    result = _load(declaration)
    assert result.failures
    assert not result.tools
    assert not result.fresh_read_actions


def test_nested_declaration_does_not_enable_fresh_reads():
    payload = {
        "genus_contract_version": "1.0",
        "handlers": {"example_tool": lambda args, ctx=None: {}},
        "effects": {"example_tool": {"fresh_read_actions": ["read"]}},
    }
    result = load_plugins(entry_points=[_ToolsEP(payload)], reserved_names=set())
    assert result.failures
    assert not result.fresh_read_actions


def test_a_fresh_read_declaration_cannot_reclassify_a_read_only_tool():
    result = _load({"example_tool": ["read"]}, read_only=["example_tool"])
    assert result.failures
    assert not result.tools
    assert not result.read_only
    assert not result.fresh_read_actions


@pytest.mark.parametrize("collision", ["core_tool", "create_task"])
def test_rejected_plugins_and_host_readback_tools_cannot_change_replay(monkeypatch, collision):
    from robothor.engine.runtime import effect_tools

    # The dispatcher discards the whole plugin if a single handler is reserved.
    # Its declaration must not attach to the next plugin implementing that name.
    def entry(names, *, refresh):
        payload = {
            "genus_contract_version": "1.0",
            "handlers": {name: lambda args, ctx=None: {} for name in names},
        }
        if refresh:
            payload["fresh_read_actions"] = {name: ["read"] for name in names}
        return _ToolsEP(payload)

    eps = [
        entry([collision, "example_tool"], refresh=True),
        entry(["example_tool"], refresh=False),
    ]
    monkeypatch.setattr(effect_tools, "_fresh_read_cache", None)
    monkeypatch.setattr(
        "robothor.engine.tools.dispatch.builtin_handlers", lambda: {"core_tool": None}
    )
    monkeypatch.setattr(
        "robothor.plugins.load_plugins", lambda **kw: load_plugins(entry_points=eps, **kw)
    )
    assert not effect_tools.refreshes(collision, {"action": "read"})
    if collision == "core_tool":
        assert not effect_tools.refreshes("example_tool", {"action": "read"})
