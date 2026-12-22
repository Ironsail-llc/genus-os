"""The operator's standing instructions for an agent: the file half.

One file per agent, ``brain/agents/<id>.d/operator.md``, that the operator
owns and the engine appends to the agent's prompt. What is held down here, on
a throwaway workspace in ``tmp_path`` (rule 11):

* every save is kept in a history ring of fifty, each version with who saved
  it and when;
* a version edited on disk outside the dashboard is snapshotted before a save
  replaces it, so nothing the operator wrote is lost;
* the first save keeps the empty text it replaces, so it can be undone too;
* a restore is a normal save of an earlier version;
* clearing writes an empty file rather than deleting it, so the mtime moves
  and the next run's prompt drops the section;
* an over-long text and a path-shaped stamp are refused.
"""

from __future__ import annotations

import pytest
import yaml


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    (tmp_path / "docs" / "agents").mkdir(parents=True)
    (tmp_path / "brain").mkdir()
    (tmp_path / "docs" / "agents" / "example-agent.yaml").write_text(
        yaml.safe_dump({"id": "example-agent", "name": "Example Agent"})
    )
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("ROBOTHOR_MANIFEST_DIR", raising=False)
    return tmp_path


@pytest.fixture
def store():
    from robothor.engine import operator_instructions

    return operator_instructions


def test_the_fragment_is_under_the_agents_own_brain_path(store, workspace):
    assert store.operator_path("example-agent") == (
        workspace / "brain" / "agents" / "example-agent.d" / "operator.md"
    )


def test_an_agent_without_one_reads_as_empty(store, workspace):
    assert store.read_operator("example-agent") == ""
    assert store.operator_history("example-agent") == []


def test_a_save_writes_the_file_and_answers_with_it(store, workspace):
    saved = store.write_operator("example-agent", "Copy Bob on every reply.", "alice")

    assert saved["id"] == "example-agent"
    assert saved["text"] == "Copy Bob on every reply."
    assert saved["updated_at"]
    assert store.read_operator("example-agent") == "Copy Bob on every reply."


def test_history_names_who_saved_each_version_newest_first(store, workspace):
    store.write_operator("example-agent", "First.", "alice")
    store.write_operator("example-agent", "Second.", "bob")

    history = store.operator_history("example-agent")

    assert [entry["actor"] for entry in history] == ["bob", "alice", ""]
    assert all(entry["at"] for entry in history)
    assert history[0]["chars"] == len("Second.")
    first = store.read_operator_version("example-agent", history[1]["stamp"])
    assert first["text"] == "First."
    assert first["actor"] == "alice"


def test_a_version_edited_on_disk_is_kept_before_a_save_replaces_it(store, workspace):
    store.write_operator("example-agent", "Saved in the dashboard.", "alice")
    store.operator_path("example-agent").write_text("Edited by hand.")

    store.write_operator("example-agent", "Saved again.", "bob")

    texts = [
        store.read_operator_version("example-agent", entry["stamp"])["text"]
        for entry in store.operator_history("example-agent")
    ]
    assert "Edited by hand." in texts
    assert "Saved in the dashboard." in texts


def test_history_keeps_fifty_versions(store, workspace):
    for index in range(store.OPERATOR_HISTORY_DEPTH + 5):
        store.write_operator("example-agent", f"Version {index}.", "alice")

    history = store.operator_history("example-agent")

    assert store.OPERATOR_HISTORY_DEPTH == 50
    assert len(history) == 50
    newest = store.read_operator_version("example-agent", history[0]["stamp"])
    assert newest["text"] == f"Version {store.OPERATOR_HISTORY_DEPTH + 4}."


def test_a_restore_is_a_normal_save_of_an_earlier_version(store, workspace):
    store.write_operator("example-agent", "Original.", "alice")
    store.write_operator("example-agent", "Changed.", "bob")
    original = store.operator_history("example-agent")[1]["stamp"]

    text = store.read_operator_version("example-agent", original)["text"]
    store.write_operator("example-agent", text, "carol")

    assert store.read_operator("example-agent") == "Original."
    assert store.operator_history("example-agent")[0]["actor"] == "carol"


def test_the_first_save_keeps_the_empty_text_it_replaces(store, workspace):
    store.write_operator("example-agent", "First.", "alice")

    first, before = store.operator_history("example-agent")

    assert (first["actor"], first["chars"], first["nothing_yet"]) == ("alice", 6, False)
    assert (before["actor"], before["chars"], before["nothing_yet"]) == ("", 0, True)
    assert before["at"] < first["at"]
    version = store.read_operator_version("example-agent", before["stamp"])
    assert (version["text"], version["nothing_yet"]) == ("", True)


def test_the_empty_text_before_the_first_save_is_kept_once(store, workspace):
    for text in ("First.", "", "Third."):
        store.write_operator("example-agent", text, "alice")

    history = store.operator_history("example-agent")

    assert [entry["chars"] for entry in history] == [6, 0, 6, 0]
    assert [entry["nothing_yet"] for entry in history] == [False, False, False, True]


def test_a_file_removed_by_hand_is_an_edit_like_any_other(store, workspace):
    store.write_operator("example-agent", "First.", "alice")
    store.operator_path("example-agent").unlink()

    store.write_operator("example-agent", "Second.", "bob")

    history = store.operator_history("example-agent")
    assert [(entry["actor"], entry["chars"]) for entry in history] == [
        ("bob", 7),
        ("", 0),
        ("alice", 6),
        ("", 0),
    ]
    assert [entry["nothing_yet"] for entry in history] == [False, False, False, True]


def test_a_refused_first_save_keeps_nothing(store, workspace):
    with pytest.raises(store.ManifestError):
        store.write_operator("example-agent", "First.", "alice", written_from="another text")

    assert store.operator_history("example-agent") == []


def test_clearing_writes_an_empty_file_and_moves_the_mtime(store, workspace):
    store.write_operator("example-agent", "Something.", "alice")
    path = store.operator_path("example-agent")
    before = path.stat().st_mtime_ns

    store.write_operator("example-agent", "", "alice")

    assert path.is_file()
    assert path.read_text() == ""
    assert path.stat().st_mtime_ns > before


def test_more_than_the_limit_is_a_422_and_writes_nothing(store, workspace):
    from robothor.engine.manifest_store import ManifestError

    assert store.OPERATOR_MAX_CHARS == 20_000
    with pytest.raises(ManifestError) as refused:
        store.write_operator("example-agent", "x" * (store.OPERATOR_MAX_CHARS + 1), "alice")

    assert refused.value.status_code == 422
    assert "20000" in str(refused.value.detail).replace(",", "")
    assert not store.operator_path("example-agent").exists()


@pytest.mark.parametrize("stamp", ["../x", "20261221T000000.000000Z/../../x", "current", ""])
def test_a_stamp_that_is_not_a_stamp_is_a_422(store, workspace, stamp):
    from robothor.engine.manifest_store import ManifestError

    with pytest.raises(ManifestError) as refused:
        store.read_operator_version("example-agent", stamp)

    assert refused.value.status_code == 422


def test_an_unknown_stamp_is_a_404(store, workspace):
    from robothor.engine.manifest_store import ManifestError

    with pytest.raises(ManifestError) as refused:
        store.read_operator_version("example-agent", "20260101T000000.000000Z")

    assert refused.value.status_code == 404


def test_a_path_shaped_agent_id_is_refused(store, workspace):
    from robothor.engine.manifest_store import ManifestError

    with pytest.raises(ManifestError) as refused:
        store.write_operator("../escape", "text", "alice")

    assert refused.value.status_code == 422


def test_a_fleet_snapshot_names_the_agents_it_pins():
    from robothor.templates.fleet_snapshot import FleetSnapshot

    snapshot = FleetSnapshot(
        release_id="release-1",
        source_revision="",
        platform_revision="",
        _files=(),
        _agents=("docs/agents/example-agent.yaml",),
        _knowledge=(),
        _metadata=b"{}",
    )

    assert snapshot.has_agent("example-agent")
    assert not snapshot.has_agent("other-agent")


def test_the_release_runtime_pins_only_agents_in_its_bound_release():
    from types import SimpleNamespace

    from robothor.engine.sales_runtime import NativeSalesRuntime

    runtime = NativeSalesRuntime.__new__(NativeSalesRuntime)
    runtime._snapshot = None
    assert runtime.pins("example-agent") is False

    runtime._snapshot = SimpleNamespace(has_agent=lambda agent_id: agent_id == "example-agent")
    assert runtime.pins("example-agent") is True
    assert runtime.pins("other-agent") is False


def test_a_linked_agents_directory_reads_as_unreadable(store, workspace, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (workspace / "brain" / "agents").symlink_to(outside, target_is_directory=True)

    text, readable, reason = store.read_operator_state("example-agent")

    assert (text, readable) == ("", False)
    assert reason
    assert str(outside) not in reason


# ─── Links inside the history, and bytes that are not text ───────────


def _history(workspace):
    return workspace / "brain" / "agents" / "example-agent.d" / ".history"


def test_a_linked_history_directory_is_never_written_or_read_through(
    store, workspace, tmp_path_factory
):
    outside = tmp_path_factory.mktemp("outside")
    planted = outside / "20260101T000000.000000Z.md"
    planted.write_text("Outside text.")
    _history(workspace).parent.mkdir(parents=True)
    _history(workspace).symlink_to(outside, target_is_directory=True)

    store.write_operator("example-agent", "Saved.", "alice")

    assert sorted(path.name for path in outside.iterdir()) == [planted.name]
    assert store.operator_history("example-agent") == []
    with pytest.raises(store.ManifestError) as refused:
        store.read_operator_version("example-agent", "20260101T000000.000000Z")
    assert refused.value.status_code in (404, 422)
    assert str(outside) not in str(refused.value.detail)


def test_a_linked_version_file_is_never_read_through(store, workspace, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "secret.txt").write_text("Outside text.")
    (outside / "meta.json").write_text('{"actor": "outside", "at": "outside"}')
    _history(workspace).mkdir(parents=True)
    stamp = "20260101T000000.000000Z"
    (_history(workspace) / f"{stamp}.md").symlink_to(outside / "secret.txt")
    (_history(workspace) / f"{stamp}.json").symlink_to(outside / "meta.json")

    history = store.operator_history("example-agent")
    assert all(entry["stamp"] != stamp for entry in history)
    with pytest.raises(store.ManifestError) as refused:
        store.read_operator_version("example-agent", stamp)
    assert refused.value.status_code in (404, 422)


def test_a_save_never_writes_through_a_linked_version_file(
    store, workspace, tmp_path_factory, monkeypatch
):
    from datetime import UTC, datetime

    outside = tmp_path_factory.mktemp("outside")
    (outside / "target.txt").write_text("Untouched.")
    (outside / "target.json").write_text("Untouched.")
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(store, "_now", lambda: moment)
    stamp = store._stamp(moment)
    _history(workspace).mkdir(parents=True)
    (_history(workspace) / f"{stamp}.md").symlink_to(outside / "target.txt")
    (_history(workspace) / f"{stamp}.json").symlink_to(outside / "target.json")

    store.write_operator("example-agent", "Saved.", "alice")

    assert (outside / "target.txt").read_text() == "Untouched."
    assert (outside / "target.json").read_text() == "Untouched."
    assert store.read_operator("example-agent") == "Saved."


def test_a_save_over_a_file_that_is_not_text_succeeds(store, workspace):
    path = store.operator_path("example-agent")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xfe not text \x80")

    saved = store.write_operator("example-agent", "Saved.", "alice")

    assert saved["text"] == "Saved."
    assert store.read_operator("example-agent") == "Saved."
    assert store.operator_history("example-agent")[0]["actor"] == "alice"


def test_the_prompt_limit_check_survives_an_instruction_file_that_is_not_text(store, workspace):
    (workspace / "docs" / "agents" / "example-agent.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "example-agent",
                "name": "Example Agent",
                "instruction_file": "brain/EXAMPLE.md",
            }
        )
    )
    (workspace / "brain" / "EXAMPLE.md").write_bytes(b"\xff\xfe not text \x80")

    store.check_prompt_limit("example-agent", "Copy Bob on every reply.")
