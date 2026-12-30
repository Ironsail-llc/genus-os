"""The operator's standing instructions for an agent, from the browser.

The bridge's ``/api/agent-manifests/{id}/operator-instructions`` routes are the
operator-gated, audited front door to the engine's routes of the same name.
What is held down here:

* every route calls the tenant-admin gate, GETs included;
* the save is forwarded to the acting tenant's engine with the signed-in
  operator as ``actor`` — never an actor the browser supplied;
* the audit event carries identifiers only (the character count, a restored
  stamp), never the text;
* the save says which text it was written from, so the engine can refuse one
  that would overwrite somebody else's;
* a hostile id or stamp is refused before it becomes part of an engine URL.

The engine is the real one, served in-process against ``tmp_path``
(``FakeEngine`` from ``test_agent_manifests_endpoint.py``).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_agent_manifests_endpoint import CANONICAL_SCHEMA, EXISTING, FakeEngine  # noqa: E402

URL = "/api/agent-manifests/demo-agent/operator-instructions"
EVENT = "helm.agent_manifest.operator_instructions"
TEXT = "Copy Bob on every reply."


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    manifests = tmp_path / "docs" / "agents"
    manifests.mkdir(parents=True)
    (tmp_path / "brain").mkdir()
    (manifests / "schema.yaml").write_bytes(CANONICAL_SCHEMA.read_bytes())
    (manifests / "demo-agent.yaml").write_text(yaml.safe_dump(EXISTING, sort_keys=False))
    (tmp_path / "brain" / "DEMO_AGENT.md").write_text("# Demo Agent\n\nShipped.\n")
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("ROBOTHOR_MANIFEST_DIR", raising=False)
    return tmp_path


@pytest.fixture
def fake_engine(monkeypatch, active_teaching_account):
    engine = FakeEngine(monkeypatch)
    with patch("routers.agent_manifests.engine_request", new=engine):
        yield engine


@pytest.fixture
def client(controls_client_as_operator):
    return controls_client_as_operator


def _fragment(workspace: Path) -> Path:
    return workspace / "brain" / "agents" / "demo-agent.d" / "operator.md"


def _save(client, text: str, **more):
    """As the page does: read it, then send back which text was read."""
    read = client.get(URL).json()["read_stamp"]
    return client.put(URL, json={"text": text, "read_stamp": read, **more})


def test_every_route_calls_the_tenant_admin_gate_including_the_gets():
    import inspect

    from routers import agent_operator_instructions

    routes = agent_operator_instructions.router.routes
    assert len(routes) == 4
    ungated = [
        f"{sorted(route.methods)} {route.path}"
        for route in routes
        if "require_tenant_admin(" not in inspect.getsource(route.endpoint)
    ]
    assert not ungated, f"routes without the tenant admin gate: {ungated}"


def test_a_viewer_can_neither_read_nor_save(controls_client_as_viewer, workspace, fake_engine):
    assert controls_client_as_viewer.get(URL).status_code == 403
    assert controls_client_as_viewer.put(URL, json={"text": TEXT}).status_code == 403
    assert controls_client_as_viewer.get(f"{URL}/history").status_code == 403
    assert fake_engine.forwarded == []
    assert not _fragment(workspace).exists()


def test_a_service_token_cannot_save(controls_client_as_service, workspace, fake_engine):
    assert controls_client_as_service.put(URL, json={"text": TEXT}).status_code == 403
    assert not _fragment(workspace).exists()


def test_a_save_is_forwarded_and_written_by_the_engine(client, workspace, fake_engine):
    response = _save(client, TEXT)

    assert response.status_code == 200, response.text
    assert response.json()["text"] == TEXT
    assert ("PUT", "/api/admin/agent-manifests/demo-agent/operator-instructions") in (
        fake_engine.forwarded
    )
    assert _fragment(workspace).read_text() == TEXT
    assert client.get(URL).json()["text"] == TEXT


def test_the_actor_is_the_signed_in_operator_not_the_browsers_claim(client, workspace, fake_engine):
    assert _save(client, TEXT, actor="mallory").status_code == 200

    history = client.get(f"{URL}/history").json()["history"]

    assert history[0]["actor"] == "operator-1"


def test_history_and_one_version_are_forwarded(client, workspace, fake_engine):
    _save(client, "First.")
    _save(client, "Second.")

    history = client.get(f"{URL}/history").json()["history"]
    older = client.get(f"{URL}/history/{history[1]['stamp']}")

    assert older.status_code == 200, older.text
    assert older.json()["text"] == "First."


def test_the_save_is_audited_with_identifiers_only(client, workspace, fake_engine):
    with patch("routers.agent_operator_instructions.audited") as audit:
        assert _save(client, TEXT).status_code == 200

    assert audit.call_args.args[1] == EVENT
    assert audit.call_args.kwargs["action"] == "demo-agent"
    assert audit.call_args.kwargs["chars"] == len(TEXT)
    assert TEXT not in json.dumps(audit.call_args.kwargs, default=str)


def test_a_restore_names_the_version_it_restored(client, workspace, fake_engine):
    _save(client, "First.")
    _save(client, "Second.")
    stamp = client.get(f"{URL}/history").json()["history"][1]["stamp"]

    with patch("routers.agent_operator_instructions.audited") as audit:
        response = _save(client, "First.", restored_from=stamp)

    assert response.status_code == 200, response.text
    assert audit.call_args.kwargs["restored_from"] == stamp


@pytest.mark.parametrize("restore", [False, True])
def test_a_page_cannot_write_over_instructions_it_never_read(
    client, workspace, fake_engine, restore
):
    assert _save(client, "Original.").status_code == 200
    stamp = client.get(f"{URL}/history").json()["history"][0]["stamp"]
    unreadable = b"\xff\xfe"
    _fragment(workspace).write_bytes(unreadable)
    read = client.get(URL).json()
    assert read["readable"] is False and read["text"] == ""
    with patch("routers.agent_operator_instructions.audited") as audit:
        response = _save(client, "Original.", **({"restored_from": stamp} if restore else {}))
    assert response.status_code == 422
    assert "read" in response.json()["detail"]
    assert _fragment(workspace).read_bytes() == unreadable
    audit.assert_not_called()


def test_a_direct_engine_repair_stamp_cannot_be_used_in_the_browser(client, workspace, fake_engine):
    from hashlib import sha256

    assert _save(client, "Original.").status_code == 200
    raw = b"\xffcopy"
    _fragment(workspace).write_bytes(raw)
    repair = "repair-" + sha256(raw).hexdigest()
    assert client.get(URL).json()["read_stamp"] == ""
    with patch("routers.agent_operator_instructions.audited") as audit:
        result = client.put(URL, json={"text": "Lost.", "read_stamp": repair})
    assert result.status_code == 422
    assert _fragment(workspace).read_bytes() == raw
    audit.assert_not_called()


@pytest.mark.parametrize("missing", [False, True])
def test_restore_verifies_the_selected_version_before_save_or_audit(
    client, workspace, fake_engine, missing
):
    assert _save(client, "Original.").status_code == 200
    assert _save(client, "Current.").status_code == 200
    before = client.get(f"{URL}/history").json()["history"]
    stamp = "20000101T010101.000000Z" if missing else before[1]["stamp"]
    with patch("routers.agent_operator_instructions.audited") as audit:
        response = _save(client, "Unrelated.", restored_from=stamp)
    assert response.status_code == (404 if missing else 422), response.text
    audit.assert_not_called()
    assert _fragment(workspace).read_text() == "Current."
    assert client.get(f"{URL}/history").json()["history"] == before


def test_restore_compares_the_text_as_read_back_from_disk(client, workspace, fake_engine):
    assert _save(client, "First.\nSecond.").status_code == 200
    assert _save(client, "Current.").status_code == 200
    stamp = client.get(f"{URL}/history").json()["history"][1]["stamp"]
    with patch("routers.agent_operator_instructions.audited") as audit:
        response = _save(client, "First.\r\nSecond.", restored_from=stamp)
    assert response.status_code == 200, response.text
    assert audit.call_args.kwargs["restored_from"] == stamp
    assert _fragment(workspace).read_text() == "First.\nSecond."


@pytest.mark.parametrize("restored", [False, True])
def test_a_save_does_not_overwrite_what_somebody_saved_meanwhile(
    client, workspace, fake_engine, restored
):
    """Nor does a restore: both are the text of a page that is out of date."""
    from robothor.engine import operator_instructions

    _save(client, "First.")
    more = {"read_stamp": client.get(URL).json()["read_stamp"]}
    if restored:
        more["restored_from"] = client.get(f"{URL}/history").json()["history"][1]["stamp"]
    operator_instructions.write_operator("demo-agent", "From the chat.", "bob")

    with patch("routers.agent_operator_instructions.audited") as audit:
        response = client.put(URL, json={"text": "", **more})

    assert response.status_code == 409
    assert "changed since they were read" in response.json()["detail"]
    audit.assert_not_called()
    assert _fragment(workspace).read_text() == "From the chat."
    assert client.get(URL).json()["last_change"]["actor"] == "bob"


def test_a_refused_save_is_the_engines_own_answer_and_not_audited(client, workspace, fake_engine):
    with patch("routers.agent_operator_instructions.audited") as audit:
        response = _save(client, "x" * 20_001)

    assert response.status_code == 422
    audit.assert_not_called()
    assert not _fragment(workspace).exists()


def test_a_hostile_id_never_reaches_the_engine(client, workspace, fake_engine):
    response = client.put(
        "/api/agent-manifests/Not_An_Id/operator-instructions", json={"text": TEXT}
    )

    assert response.status_code == 422
    assert fake_engine.forwarded == []


def test_a_hostile_stamp_never_reaches_the_engine(client, workspace, fake_engine):
    response = client.get(f"{URL}/history/not-a-stamp")

    assert response.status_code == 422
    assert fake_engine.forwarded == []


@pytest.mark.parametrize("problem", ["invalid", "missing-stamp", "collision", "digest"])
def test_a_broken_pending_revision_is_not_an_edit_conflict(
    client, workspace, fake_engine, caplog, problem
):
    assert _save(client, "In use.").status_code == 200
    previous = client.get(f"{URL}/history").json()["history"]
    path = _fragment(workspace).parent / ".history"
    first = path / (previous[0]["stamp"] + ".json")
    row = json.loads(first.read_text())
    if problem == "missing-stamp":
        del row["stamp"]
    if problem == "digest":
        row["read_stamp"] = "invalid"
    damage = "{invalid" if problem == "invalid" else json.dumps(row)
    pending = path / ".publishing.json"
    pending.write_text(damage)
    read = client.get(URL).json()
    assert read["text"] == "In use."
    with patch("routers.agent_operator_instructions.audited") as audit:
        refused = _save(client, "Changed.")
    assert refused.status_code == 423, refused.text
    assert "review" in refused.json()["detail"].lower()
    assert str(path) not in refused.text
    assert client.get(f"{URL}/history").json()["history"] == previous
    assert "needs review" in caplog.text and "In use." not in caplog.text
    assert _fragment(workspace).read_text() == "In use."
    assert pending.read_text() == damage
    audit.assert_not_called()
