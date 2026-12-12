"""A plugin declares which of its own tools act outside the platform.

An agent in ``shadow`` mode runs every tool except the ones that reach a
person or an external system; those are recorded instead of run. Core knows
its own outward tools, but a plugin's message-sending or external-write tool
is a fact only the plugin can state, so the ``genus.tools`` payload carries it
beside ``read_only``, ``effects`` and ``remote`` -- under the same rules: a
list of names, only tools the plugin provides, all-or-nothing.

A tool cannot be both: a read-only tool has no side effect anywhere, so
calling it outward is a contradiction the loader refuses rather than guesses.
"""

from __future__ import annotations

from robothor.plugins import loader


class _EP:
    def __init__(self, name, group, payload):
        self.name, self.group, self._p = name, group, payload

    def load(self):
        return self._p


def _tools_payload(**extra):
    return {
        "genus_contract_version": loader.CONTRACT_VERSION,
        "handlers": {"probe_send": lambda a, c: None, "probe_read": lambda a, c: None},
        **extra,
    }


def _load(**extra):
    return loader.load_plugins(
        entry_points=[_EP("p", "genus.tools", _tools_payload(**extra))],
        reserved_names=set(),
    )


def test_a_plugin_can_declare_a_tool_outward():
    result = _load(outward=["probe_send"])
    assert not result.failures, result.failures
    assert result.outward == {"probe_send"}


def test_silence_declares_nothing_outward():
    result = _load()
    assert not result.failures, result.failures
    assert result.outward == set()


def test_a_read_only_tool_cannot_be_outward():
    result = _load(read_only=["probe_send"], outward=["probe_send"])
    assert result.failures, "a tool declared both read-only and outward must be refused"
    assert "read_only" in result.failures[0].reason
    assert result.outward == set()
    assert result.read_only == set(), "the refusal is all-or-nothing"
    assert result.tools == {}


def test_a_plugin_may_not_declare_a_tool_it_does_not_own():
    result = _load(outward=["gws_gmail_send"])
    assert result.failures
    assert "not provided by this plugin" in result.failures[0].reason
    assert result.outward == set()


def test_a_malformed_declaration_is_refused_not_guessed():
    result = _load(outward="probe_send")
    assert result.failures, "a string where a list belongs must fail closed"
    assert result.outward == set()
