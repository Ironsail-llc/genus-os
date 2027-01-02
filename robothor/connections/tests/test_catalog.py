"""The apps an admin offers: declared once, secret-free, read by every service."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from robothor.connections import catalog
from robothor.connections.catalog import Connector
from robothor.connections.errors import UnknownConnector

NOTES = {
    "id": "notes",
    "name": "Notes",
    "mcp_url": "https://notes.example.com/mcp",
    "client_id": "genus",
    "scopes": ["notes.read", "notes.write"],
    "authorization_servers": ["https://login.example.com"],
}


def test_only_the_declared_addresses_may_be_called():
    connector = Connector.model_validate({**NOTES, "other_origins": ["https://tokens.example.com"]})
    for allowed in (
        "https://notes.example.com/.well-known/oauth-protected-resource",
        "https://login.example.com:443/token",
        "https://tokens.example.com/token",
    ):
        assert connector.may_call(allowed), allowed
    for refused in (
        "http://login.example.com/token",
        "https://login.example.com:8443/token",
        "https://login.example.com.evil.example/token",
        "https://user" + "@login.example.com/token",
        "https://evil.example/login.example.com",
        "not a url",
        "https://[",
    ):
        assert not connector.may_call(refused), refused


@pytest.mark.parametrize(
    "change",
    [
        {"client_secret": "hunter2"},
        {"mcp_url": "http://notes.example.com/mcp"},
        {"mcp_url": "https://notes.example.com/mcp?key=hunter2"},
        {"mcp_url": "https://alice:hunter2" + "@notes.example.com/mcp"},
        {"authorization_servers": []},
        {"authorization_servers": ["http://login.example.com"]},
        {"other_origins": ["ftp://tokens.example.com"]},
        {"id": "Notes App"},
        {"scopes": ["notes read"]},
        {"client_id": ""},
    ],
)
def test_a_declaration_that_is_unsafe_or_carries_a_secret_is_refused(change):
    with pytest.raises(ValueError) as refused:
        Connector.model_validate({**NOTES, **change})
    assert "hunter2" not in str(refused.value)


def test_plain_http_is_allowed_to_this_machine_only():
    local = {"mcp_url": "http://127.0.0.1:9/mcp", "authorization_servers": ["http://localhost:9"]}
    assert Connector.model_validate({**NOTES, **local}).may_call("http://localhost:9/token")


@pytest.mark.integration
def test_each_company_has_its_own_list(world):
    notes = Connector.model_validate(NOTES)
    catalog.put(world.ours, notes)
    catalog.put(world.ours, notes.model_copy(update={"name": "Team notes"}))
    assert [c.name for c in catalog.offered(world.ours)] == ["Team notes"]
    assert catalog.get(world.ours, "notes").name == "Team notes"
    assert catalog.offered(world.theirs) == []
    with pytest.raises(UnknownConnector):
        catalog.get(world.theirs, "notes")
    assert catalog.remove(world.theirs, "notes") is False
    assert catalog.remove(world.ours, "notes") is True
    with pytest.raises(UnknownConnector):
        catalog.get(world.ours, "notes")


@pytest.mark.integration
def test_an_admin_declares_lists_and_removes_an_app_from_the_shell(world, tmp_path, capsys):
    from robothor.cli.connector import cmd_connector

    def run(command: str, **args) -> int:
        return cmd_connector(SimpleNamespace(connector_command=command, tenant=world.ours, **args))

    declared = tmp_path / "notes.yaml"
    declared.write_text(
        "id: notes\nname: Notes\nmcp_url: https://notes.example.com/mcp\nclient_id: genus\n"
        "scopes: [notes.read]\nauthorization_servers: [https://login.example.com]\n"
    )
    assert run("set", file=str(declared)) == 0
    assert catalog.get(world.ours, "notes").scopes == ["notes.read"]
    assert run("list") == 0
    assert "https://notes.example.com/mcp" in capsys.readouterr().out

    declared.write_text(declared.read_text() + "client_secret: hunter2\n")
    assert run("set", file=str(declared)) == 1
    said = capsys.readouterr()
    assert "client_secret" in said.out + said.err
    assert "hunter2" not in said.out + said.err

    assert run("remove", id="notes") == 0
    assert run("remove", id="notes") == 1
    assert run("set", file=str(tmp_path / "absent.yaml")) == 1
