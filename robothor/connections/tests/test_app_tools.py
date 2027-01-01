"""Using an app as one person: their tools, their data, their sign-in."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from robothor.connections import catalog, service, store, tools
from robothor.connections.errors import (
    Blocked,
    NotConnected,
    SignInRequired,
    TemporarilyUnavailable,
    UnknownConnector,
    UnknownTool,
)
from robothor.connections.tests.fake_tools_app import _tool, connect, tools_app  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
def app(world, tools_app):  # noqa: F811
    catalog.put(world.ours, catalog.Connector.model_validate(tools_app.declaration()))
    tools_app.tokens = {
        "alice": connect(tools_app, world.ours, world.alice, "alice", "Alice's plan"),
        "bob": connect(tools_app, world.ours, world.bob, "bob", "Bob's plan"),
    }
    return tools_app


def offer(world, app, **change) -> None:
    catalog.put(world.ours, catalog.Connector.model_validate(app.declaration(**change)))


def names(world, who: str) -> list[str]:
    found = asyncio.run(tools.list_tools(world.ours, getattr(world, who), "notes"))
    return [tool.name for tool in found]


def look(world, who: str = "alice", tool: str = "list_notes", **given):
    return asyncio.run(tools.use(world.ours, getattr(world, who), "notes", tool, given))


def change(world, tool: str = "create_note", **given):
    return asyncio.run(tools.change(world.ours, world.alice, "notes", tool, given))


@pytest.mark.parametrize("as_events", [False, True])
def test_each_person_has_their_own_tools_and_notes(world, app, as_events):
    app.as_events = as_events
    app.extra_tools["bob"] = [_tool("share_note", title="string")]
    assert "share_note" in names(world, "bob") and "share_note" not in names(world, "alice")
    (mine, answer), (_, other) = look(world), look(world, "bob")
    assert mine.reads and (answer.state, answer.text) == ("done", '["Alice\'s plan"]')
    assert other.text == '["Bob\'s plan"]'


def test_a_tool_that_does_not_say_it_reads_is_not_run(world, app):
    for name in ("create_note", "delete_note"):
        tool, answer = look(world, tool=name, title="New")
        assert not tool.reads and answer is None
    assert app.calls == []
    assert change(world, title="New").state == "done"
    assert app.calls == [("alice", "create_note", {"title": "New"})]


def test_a_tool_the_person_does_not_have_is_unknown(world, app):
    with pytest.raises(UnknownTool):
        look(world, tool="share_note")


@pytest.mark.parametrize("what", ["look", "change"])
def test_a_refused_token_is_renewed_once_and_the_call_made_once(world, app, what):
    app.dead_tokens.add(app.tokens["alice"])
    answer = look(world)[1] if what == "look" else change(world, title="New")
    assert answer.state == "done"
    assert len(app.calls) == 1 and len(app.token_requests("refresh_token")) == 1


def test_an_app_that_refuses_the_renewed_token_too_asks_for_a_new_sign_in(world, app, monkeypatch):
    monkeypatch.setattr(type(app), "sign_in", lambda self, who="": ("dead", self.secret("refresh")))
    app.dead_tokens.add(app.tokens["alice"])
    with pytest.raises(SignInRequired):
        change(world, title="New")
    assert app.calls == [] and len(app.token_requests("refresh_token")) == 1


def test_without_a_connection_nobody_elses_is_used(world, app):
    asyncio.run(service.disconnect(world.ours, world.alice, "notes"))
    app.asked.clear()
    for ask in (
        lambda: look(world),
        lambda: change(world, title="x"),
        lambda: names(world, "alice"),
    ):
        with pytest.raises(NotConnected):
            ask()
    assert app.asked == []


@pytest.mark.parametrize(
    ("trouble", "state"),
    [("refuse", "failed"), (403, "failed"), (500, "unknown"), ("hang up", "unknown")],
)
def test_a_change_says_whether_it_was_made(world, app, trouble, state):
    app.trouble = trouble
    answer = change(world, title="New")
    assert answer.state == state
    if trouble == "refuse":
        assert answer.text == "The notebook is closed."
    assert len(app.calls) == (1 if trouble == "hang up" else 0), "never sent again"


def test_an_app_that_is_down_is_an_error_and_not_a_maybe(world, app):
    app.server.shutdown()
    app.server.server_close()
    with pytest.raises(TemporarilyUnavailable):
        change(world, title="New")


def test_no_token_reaches_the_log_or_an_error(world, app, caplog):
    caplog.set_level(logging.DEBUG)
    app.trouble = 500
    said = [change(world, title="New").text, str(look(world))]
    assert not [s for s in app.secrets if s in caplog.text or s in "".join(said)]


# ─── what an admin decides ───────────────────────────────────────────────


def test_an_app_can_be_for_some_roles(world, app, monkeypatch):
    offer(world, app, roles=["admin"])
    for ask in (
        lambda: look(world),
        lambda: change(world, title="x"),
        lambda: asyncio.run(service.start(world.ours, world.alice, "notes")),
        lambda: asyncio.run(service.usable_token(world.ours, world.alice, "notes")),
    ):
        with pytest.raises(UnknownConnector):
            ask()
    assert [c.state for c in service.listing(world.ours, world.alice)] == ["not_offered"]
    world.sql("UPDATE user_accounts SET role = 'admin' WHERE id = %s", (world.alice,))
    assert look(world)[1].state == "done"
    assert [c.state for c in service.listing(world.ours, world.alice)] == ["connected"]
    store.delete(store.Owner(world.ours, world.bob, "notes"))
    assert service.listing(world.ours, world.bob) == [], "not even named to others"


def test_a_blocked_tool_is_neither_shown_nor_run(world, app):
    offer(world, app, blocked_tools=["delete_*"])
    assert names(world, "alice") == ["list_notes", "create_note", "run_action"]
    for ask in (look, change):
        with pytest.raises(Blocked):
            ask(world, tool="delete_note", title="x")
    assert app.calls == []


def test_one_tool_that_runs_many_actions_can_be_blocked_by_action(world, app):
    offer(
        world,
        app,
        blocked_tools=[{"tool": "run_action", "argument": "action", "values": ["notes_publish*"]}],
    )
    assert "run_action" in names(world, "alice")
    for action in ("notes_publish", " Notes_Publish.post ", None, ["notes_publish"]):
        with pytest.raises(Blocked):
            change(world, "run_action", action=action)
    with pytest.raises(Blocked):
        change(world, "run_action", body={})
    assert app.calls == []
    assert change(world, "run_action", action="notes_tidy").state == "done"


@pytest.mark.parametrize(
    "action",
    ["order_sign", " Order_SIGN\n", "x_Transmit_all", "a_transmit", 7, None, ["order_sign"], {}],
)
def test_a_family_of_actions_is_blocked_by_pattern(world, app, action):
    rule = {"tool": "run_*", "argument": "action", "values": ["*_sign", "*_transmit*"]}
    offer(world, app, blocked_tools=[rule], read_tools=["run_action"])
    for ask in (look, change):
        with pytest.raises(Blocked):
            ask(world, tool="run_action", action=action)
    with pytest.raises(Blocked):
        change(world, "run_action", Action="order_sign")
    assert app.calls == []
    assert change(world, "run_action", action="order_signature_list").state == "done"


def test_an_admin_can_say_which_calls_only_read(world, app):
    rule = {"tool": "run_action", "argument": "action", "values": ["get_*", "*_list"]}
    offer(world, app, read_tools=["delete_note", rule])
    for action in ("get_order", " Orders_List "):
        tool, answer = look(world, tool="run_action", action=action)
        assert tool.reads and answer.state == "done", action
    assert look(world, tool="delete_note", title="x")[1].state == "done"
    assert len(app.calls) == 3
    for given in ({"action": "close_order"}, {"action": ["get_order"]}, {"action": None}, {}):
        tool, answer = look(world, tool="run_action", **given)
        assert not tool.reads and answer is None, given
    assert look(world, tool="create_note", title="x")[1] is None
    assert len(app.calls) == 3, "what was not declared waits"


def test_blocked_wins_over_read(world, app):
    offer(world, app, read_tools=["*"], blocked_tools=["delete_*"])
    with pytest.raises(Blocked):
        look(world, tool="delete_note", title="x")
    assert "delete_note" not in names(world, "alice") and app.calls == []


@pytest.mark.parametrize(
    "bad",
    [
        {"roles": ["everyone"]},
        {"roles": []},
        {"blocked_tools": [""]},
        {"blocked_tools": [{"tool": "run_action", "values": ["x"]}]},
        {"blocked_tools": [{"tool": "run_action", "argument": "action", "values": []}]},
        {"read_tools": [""]},
        {"read_tools": [{"tool": "run_action", "values": ["x"]}]},
    ],
)
def test_a_declaration_that_says_it_wrong_is_refused(app, bad):
    with pytest.raises(ValueError):
        catalog.Connector.model_validate(app.declaration(**bad))


def test_the_command_says_who_may_use_an_app(world, app, tmp_path, capsys):
    import yaml

    from robothor.cli.connector import cmd_connector

    file = tmp_path / "notes.yaml"
    file.write_text(yaml.safe_dump(app.declaration(roles=["admin"], blocked_tools=["delete_*"])))
    args = {"tenant": world.ours, "file": str(file)}
    assert cmd_connector(SimpleNamespace(connector_command="set", **args)) == 0
    assert cmd_connector(SimpleNamespace(connector_command="list", **args)) == 0
    said = capsys.readouterr().out
    assert "roles: admin" in said and "blocked tools: 1" in said
