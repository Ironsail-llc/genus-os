"""The operator's standing instructions for an agent: the file half.

One file per agent, ``brain/agents/<id>.d/operator.md``, that the operator
owns and the engine appends to the agent's prompt. What is held down here, on
a throwaway workspace in ``tmp_path`` (rule 11):

* every save is kept in a history ring of fifty, each version with who saved
  it and when;
* a text changed on disk outside Genus is shown with the file's time and
  nobody's name, and kept before a save replaces it, so nothing is lost;
* a version is one file with its text inside, so a script that rewrites every
  ``*.md`` changes the text in force and no version; one that rewrites the
  versions too leaves words that fit no stamp, and so have nobody's name;
* the first save keeps the empty text it replaces, so it can be undone too;
* a restore is a normal save of an earlier version;
* clearing writes an empty file rather than deleting it, so the mtime moves
  and the next run's prompt drops the section;
* an over-long text and a path-shaped stamp are refused.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime

import pytest
import yaml

AGENT = "example-agent"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    (tmp_path / "docs" / "agents").mkdir(parents=True)
    (tmp_path / "brain").mkdir()
    (tmp_path / "docs" / "agents" / "example-agent.yaml").write_text(
        yaml.safe_dump({"id": AGENT, "name": "Example Agent"})
    )
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("ROBOTHOR_MANIFEST_DIR", raising=False)
    return tmp_path


@pytest.fixture
def store():
    from robothor.engine import operator_instructions

    return operator_instructions


def test_the_fragment_is_under_the_agents_own_brain_path(store, workspace):
    assert store.operator_path(AGENT) == (
        workspace / "brain" / "agents" / "example-agent.d" / "operator.md"
    )


def test_an_agent_without_one_reads_as_empty(store, workspace):
    assert store.read_operator(AGENT) == ""
    assert store.operator_history(AGENT) == []


def test_a_save_writes_the_file_and_answers_with_it(store, workspace):
    saved = store.write_operator(AGENT, "Copy Bob on every reply.", "alice")

    assert saved["id"] == AGENT
    assert saved["text"] == "Copy Bob on every reply."
    assert saved["updated_at"]
    assert store.read_operator(AGENT) == "Copy Bob on every reply."


def test_history_names_who_saved_each_version_newest_first(store, workspace):
    store.write_operator(AGENT, "First.", "alice")
    store.write_operator(AGENT, "Second.", "bob")

    history = store.operator_history(AGENT)

    assert [entry["actor"] for entry in history] == ["bob", "alice", ""]
    assert all(entry["at"] for entry in history)
    assert history[0]["chars"] == len("Second.")
    first = store.read_operator_version(AGENT, history[1]["stamp"])
    assert first["text"] == "First."
    assert first["actor"] == "alice"


def test_a_version_edited_on_disk_is_kept_before_a_save_replaces_it(store, workspace):
    store.write_operator(AGENT, "Saved in the dashboard.", "alice")
    store.operator_path(AGENT).write_text("Edited by hand.")

    store.write_operator(AGENT, "Saved again.", "bob")

    texts = [
        store.read_operator_version(AGENT, entry["stamp"])["text"]
        for entry in store.operator_history(AGENT)
    ]
    assert "Edited by hand." in texts
    assert "Saved in the dashboard." in texts


# ─── A change nobody made here ───────────────────────────────────────


def _versions(store) -> list[dict]:
    """Every kept version with its text, newest first."""
    stamps = [row["stamp"] for row in store.operator_history(AGENT) if row["stamp"]]
    return [store.read_operator_version(AGENT, stamp) for stamp in stamps]


def test_a_script_that_rewrites_every_md_file_changes_no_version(store, workspace):
    """The text it leaves is nobody's; what each person saved stays theirs."""
    store.write_operator(AGENT, "Copy Bob on every reply.", "alice")
    store.write_operator(AGENT, "Copy Bob on every first reply.", "carol")
    kept = _versions(store)

    for path in (workspace / "brain").rglob("*.md"):
        path.write_text(path.read_text().replace("Bob", "Eve"))

    assert store.read_operator(AGENT) == "Copy Eve on every first reply."
    assert _versions(store) == kept
    assert [row["actor"] for row in store.operator_history(AGENT)] == ["", "carol", "alice", ""]


def test_a_version_a_script_rewrote_has_nobodys_name_any_more(store, workspace):
    """Else the words a loop over every file leaves stand under the last person's."""
    store.write_operator(AGENT, "Copy Bob on every reply.", "alice", reason="It left Bob out.")
    store.write_operator(AGENT, "Sign off as the team.", "carol", reason="It signed as Bob.")
    store.write_operator(AGENT, "Never chase Bob on a Friday.", "alice", reason="Why.")
    moment = datetime(2026, 5, 1, tzinfo=UTC)

    for path in (workspace / "brain").rglob("*"):
        if path.is_file():
            path.write_text(path.read_text().replace("Bob", "Eve"))
            os.utime(path, (moment.timestamp(), moment.timestamp()))

    rows = store.operator_history(AGENT)
    assert [row["actor"] for row in rows] == ["", "carol", "", ""]
    # The text in force is that version, as before; it is not shown twice.
    assert store.read_operator_version(AGENT, rows[0]["stamp"])["text"] == (
        "Never chase Eve on a Friday."
    )
    for row in (rows[0], rows[2]):
        assert (row["at"], row["reason"], row["nothing_yet"]) == (moment.isoformat(), "", False)
    assert rows[3]["nothing_yet"] is True


@pytest.mark.parametrize("year", [2001, 2026, 2099])
def test_a_text_changed_on_disk_has_the_files_time_and_nobodys_name(store, workspace, year):
    """Before any save, whatever the file's time is, and after the one that undoes it."""
    store.write_operator(AGENT, "Saved.", "alice", reason="Why.")
    moment = datetime(year, 5, 1, tzinfo=UTC)
    store.operator_path(AGENT).write_text("Changed on disk.")
    os.utime(store.operator_path(AGENT), (moment.timestamp(), moment.timestamp()))
    outside = {"actor": "", "at": moment.isoformat(), "reason": "", "chars": 16}

    changed, saved, _before = store.operator_history(AGENT)

    assert changed == {**outside, "stamp": "", "nothing_yet": False}
    assert (saved["actor"], saved["reason"], saved["chars"]) == ("alice", "Why.", 6)

    text = store.read_operator_version(AGENT, saved["stamp"])["text"]
    store.write_operator(AGENT, text, "alice")

    assert store.read_operator(AGENT) == "Saved."
    history = store.operator_history(AGENT)
    assert [row["actor"] for row in history] == ["alice", "", "alice", ""]
    assert history[1] == {**outside, "stamp": history[1]["stamp"], "nothing_yet": False}
    assert store.read_operator_version(AGENT, history[1]["stamp"])["text"] == "Changed on disk."


def test_a_text_nobody_saved_here_is_shown_before_the_first_save_too(store, workspace):
    path = store.operator_path(AGENT)
    path.parent.mkdir(parents=True)
    path.write_text("Put there by hand.")

    [row] = store.operator_history(AGENT)

    assert (row["stamp"], row["actor"], row["chars"], row["nothing_yet"]) == ("", "", 18, False)


def test_a_file_removed_by_hand_is_shown_without_a_time(store, workspace):
    store.write_operator(AGENT, "Saved.", "alice")
    store.operator_path(AGENT).unlink()

    changed, saved, _before = store.operator_history(AGENT)

    assert (changed["stamp"], changed["actor"], changed["at"], changed["chars"]) == ("", "", "", 0)
    assert saved["actor"] == "alice"


@pytest.mark.parametrize("text", ["One.\r\nTwo.", "One.\rTwo.", "Só\u2028 ünïcode \ufeff.\n"])
def test_a_text_just_saved_is_not_taken_for_a_change_outside(store, workspace, text):
    saved = store.write_operator(AGENT, text, "alice")

    assert [row["actor"] for row in store.operator_history(AGENT)] == ["alice", ""]
    # And the next save can be written from the answer to this one.
    store.write_operator(AGENT, "Next.", "alice", written_from=saved["read_stamp"])


# ─── What an earlier release kept, and what cannot be read ───────────


def _kept_as_a_pair(workspace, stamp: str, text: str, **meta: str) -> None:
    """A version as it was kept before its text moved into the ``.json``."""
    _history(workspace).mkdir(parents=True, exist_ok=True)
    (_history(workspace) / f"{stamp}.md").write_text(text)
    (_history(workspace) / f"{stamp}.json").write_text(json.dumps(meta))


def test_a_version_kept_as_two_files_is_still_read(store, workspace):
    stamp, at = "20260101T000000.000000Z", "2026-01-01T00:00:00+00:00"
    _kept_as_a_pair(workspace, stamp, "First.", actor="alice", at=at, reason="Why.")
    store.operator_path(AGENT).write_text("First.")

    [first] = store.operator_history(AGENT)
    assert (first["stamp"], first["actor"], first["at"], first["chars"]) == (stamp, "alice", at, 6)
    store.write_operator(AGENT, "Second.", "bob")

    second, first = _versions(store)
    assert (second["text"], second["actor"]) == ("Second.", "bob")
    assert (first["text"], first["actor"], first["reason"]) == ("First.", "alice", "Why.")


def test_a_version_kept_as_two_files_leaves_as_two_files(store, workspace):
    _kept_as_a_pair(workspace, "20260101T000000.000000Z", "First.", actor="alice")
    for index in range(store.OPERATOR_HISTORY_DEPTH + 1):
        store.write_operator(AGENT, f"Version {index}.", "alice")

    assert len(store.operator_history(AGENT)) == store.OPERATOR_HISTORY_DEPTH
    assert len(list(_history(workspace).iterdir())) == store.OPERATOR_HISTORY_DEPTH


@pytest.mark.parametrize("broken", ["{", "[]", '{"actor": "bob"}', '{"text": 5}', ""])
def test_a_version_that_cannot_be_read_does_not_hide_the_others(store, workspace, broken):
    store.write_operator(AGENT, "First.", "alice")
    stamp = "20260101T000000.000000Z"
    (_history(workspace) / f"{stamp}.json").write_text(broken)

    assert [row["actor"] for row in store.operator_history(AGENT)] == ["alice", ""]
    with pytest.raises(store.ManifestError) as refused:
        store.read_operator_version(AGENT, stamp)
    assert refused.value.status_code == 404


def test_history_keeps_fifty_versions(store, workspace):
    for index in range(store.OPERATOR_HISTORY_DEPTH + 5):
        store.write_operator(AGENT, f"Version {index}.", "alice")

    history = store.operator_history(AGENT)

    assert store.OPERATOR_HISTORY_DEPTH == 50
    assert len(history) == 50
    newest = store.read_operator_version(AGENT, history[0]["stamp"])
    assert newest["text"] == f"Version {store.OPERATOR_HISTORY_DEPTH + 4}."


def test_a_restore_is_a_normal_save_of_an_earlier_version(store, workspace):
    store.write_operator(AGENT, "Original.", "alice")
    store.write_operator(AGENT, "Changed.", "bob")
    original = store.operator_history(AGENT)[1]["stamp"]

    text = store.read_operator_version(AGENT, original)["text"]
    store.write_operator(AGENT, text, "carol")

    assert store.read_operator(AGENT) == "Original."
    assert store.operator_history(AGENT)[0]["actor"] == "carol"


def test_the_first_save_keeps_the_empty_text_it_replaces(store, workspace):
    store.write_operator(AGENT, "First.", "alice")

    first, before = store.operator_history(AGENT)

    assert (first["actor"], first["chars"], first["nothing_yet"]) == ("alice", 6, False)
    assert (before["actor"], before["chars"], before["nothing_yet"]) == ("", 0, True)
    assert before["at"] < first["at"]
    version = store.read_operator_version(AGENT, before["stamp"])
    assert (version["text"], version["nothing_yet"]) == ("", True)


def test_the_empty_text_before_the_first_save_is_kept_once(store, workspace):
    for text in ("First.", "", "Third."):
        store.write_operator(AGENT, text, "alice")

    history = store.operator_history(AGENT)

    assert [entry["chars"] for entry in history] == [6, 0, 6, 0]
    assert [entry["nothing_yet"] for entry in history] == [False, False, False, True]


def test_a_file_removed_by_hand_is_an_edit_like_any_other(store, workspace):
    store.write_operator(AGENT, "First.", "alice")
    store.operator_path(AGENT).unlink()

    store.write_operator(AGENT, "Second.", "bob")

    history = store.operator_history(AGENT)
    assert [(entry["actor"], entry["chars"]) for entry in history] == [
        ("bob", 7),
        ("", 0),
        ("alice", 6),
        ("", 0),
    ]
    assert [entry["nothing_yet"] for entry in history] == [False, False, False, True]


def test_a_refused_first_save_keeps_nothing(store, workspace):
    with pytest.raises(store.ManifestError):
        store.write_operator(AGENT, "First.", "alice", written_from="another text")

    assert store.operator_history(AGENT) == []


def test_clearing_writes_an_empty_file_and_moves_the_mtime(store, workspace):
    store.write_operator(AGENT, "Something.", "alice")
    path = store.operator_path(AGENT)
    before = path.stat().st_mtime_ns

    store.write_operator(AGENT, "", "alice")

    assert path.is_file()
    assert path.read_text() == ""
    assert path.stat().st_mtime_ns > before


def test_more_than_the_limit_is_a_422_and_writes_nothing(store, workspace):
    from robothor.engine.manifest_store import ManifestError

    assert store.OPERATOR_MAX_CHARS == 20_000
    with pytest.raises(ManifestError) as refused:
        store.write_operator(AGENT, "x" * (store.OPERATOR_MAX_CHARS + 1), "alice")

    assert refused.value.status_code == 422
    assert "20000" in str(refused.value.detail).replace(",", "")
    assert not store.operator_path(AGENT).exists()


@pytest.mark.parametrize("stamp", ["../x", "20261221T000000.000000Z/../../x", "current", ""])
def test_a_stamp_that_is_not_a_stamp_is_a_422(store, workspace, stamp):
    from robothor.engine.manifest_store import ManifestError

    with pytest.raises(ManifestError) as refused:
        store.read_operator_version(AGENT, stamp)

    assert refused.value.status_code == 422


def test_an_unknown_stamp_is_a_404(store, workspace):
    from robothor.engine.manifest_store import ManifestError

    with pytest.raises(ManifestError) as refused:
        store.read_operator_version(AGENT, "20260101T000000.000000Z")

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

    assert snapshot.has_agent(AGENT)
    assert not snapshot.has_agent("other-agent")


def test_the_release_runtime_pins_only_agents_in_its_bound_release():
    from types import SimpleNamespace

    from robothor.engine.sales_runtime import NativeSalesRuntime

    runtime = NativeSalesRuntime.__new__(NativeSalesRuntime)
    runtime._snapshot = None
    assert runtime.pins(AGENT) is False

    runtime._snapshot = SimpleNamespace(has_agent=lambda agent_id: agent_id == AGENT)
    assert runtime.pins(AGENT) is True
    assert runtime.pins("other-agent") is False


def test_a_linked_agents_directory_reads_as_unreadable(store, workspace, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (workspace / "brain" / "agents").symlink_to(outside, target_is_directory=True)

    text, readable, reason = store.read_operator_state(AGENT)

    assert (text, readable) == ("", False)
    assert reason
    assert str(outside) not in reason


# ─── Links inside the history, and bytes that are not text ───────────


def _history(workspace):
    return workspace / "brain" / "agents" / "example-agent.d" / ".history"


@pytest.mark.parametrize("before", [None, "", "By hand."])
def test_a_linked_history_directory_is_never_written_or_read_through(
    store, workspace, tmp_path_factory, before
):
    """A save is refused, not made without a version of what it replaces."""
    outside = tmp_path_factory.mktemp("outside")
    planted = outside / "20260101T000000.000000Z.md"
    planted.write_text("Outside text.")
    _history(workspace).parent.mkdir(parents=True)
    _history(workspace).symlink_to(outside, target_is_directory=True)
    if before is not None:
        store.operator_path(AGENT).write_text(before)

    with pytest.raises(store.ManifestError) as refused:
        store.write_operator(AGENT, "Saved.", "alice")

    assert (refused.value.status_code, refused.value.detail) == (422, store.LINKED)
    assert store.read_operator(AGENT) == (before or "")
    assert store.operator_path(AGENT).exists() is (before is not None)
    assert sorted(path.name for path in outside.iterdir()) == [planted.name]
    assert store.operator_history(AGENT) == []
    with pytest.raises(store.ManifestError) as refused:
        store.read_operator_version(AGENT, "20260101T000000.000000Z")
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

    history = store.operator_history(AGENT)
    assert all(entry["stamp"] != stamp for entry in history)
    with pytest.raises(store.ManifestError) as refused:
        store.read_operator_version(AGENT, stamp)
    assert refused.value.status_code in (404, 422)


def test_a_save_never_writes_through_a_linked_version_file(
    store, workspace, tmp_path_factory, monkeypatch
):
    from datetime import UTC, datetime

    from robothor.engine import text_history

    outside = tmp_path_factory.mktemp("outside")
    (outside / "target.txt").write_text("Untouched.")
    (outside / "target.json").write_text("Untouched.")
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(text_history, "now", lambda: moment)
    stamp = text_history.stamp_of(moment)
    _history(workspace).mkdir(parents=True)
    (_history(workspace) / f"{stamp}.md").symlink_to(outside / "target.txt")
    (_history(workspace) / f"{stamp}.json").symlink_to(outside / "target.json")

    store.write_operator(AGENT, "Saved.", "alice")

    assert (outside / "target.txt").read_text() == "Untouched."
    assert (outside / "target.json").read_text() == "Untouched."
    assert store.read_operator(AGENT) == "Saved."


def test_a_save_over_a_file_that_is_not_text_succeeds(store, workspace):
    path = store.operator_path(AGENT)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xfe not text \x80")

    saved = store.write_operator(AGENT, "Saved.", "alice")

    assert saved["text"] == "Saved."
    assert store.read_operator(AGENT) == "Saved."
    assert store.operator_history(AGENT)[0]["actor"] == "alice"


def test_the_prompt_limit_check_survives_an_instruction_file_that_is_not_text(store, workspace):
    (workspace / "docs" / "agents" / "example-agent.yaml").write_text(
        yaml.safe_dump(
            {
                "id": AGENT,
                "name": "Example Agent",
                "instruction_file": "brain/EXAMPLE.md",
            }
        )
    )
    (workspace / "brain" / "EXAMPLE.md").write_bytes(b"\xff\xfe not text \x80")

    store.check_prompt_limit(AGENT, "Copy Bob on every reply.")


@pytest.mark.parametrize("fail_at", [1, 2])
def test_history_must_be_writable_before_changing_the_live_fragment(
    store, workspace, monkeypatch, fail_at
):
    path = store.operator_path(AGENT)
    path.parent.mkdir(parents=True)
    path.write_text("Original local instructions.")
    real = store.store.write_atomically
    attempted = []

    def write(target, text, **kwargs):
        if target.parent == _history(workspace):
            attempted.append(target)
            if len(attempted) == fail_at:
                raise OSError("private workspace path")
        real(target, text, **kwargs)

    monkeypatch.setattr(store.store, "write_atomically", write)
    with pytest.raises(store.ManifestError) as refused:
        store.write_operator(AGENT, "New text.", "alice")
    assert refused.value.status_code == 422
    assert "private" not in refused.value.detail
    assert store.read_operator(AGENT) == "Original local instructions."
    assert all(row["actor"] != "alice" for row in store.operator_history(AGENT))


@pytest.mark.parametrize("published", [False, True])
def test_an_interrupted_write_recovers_only_the_revision_that_reached_the_prompt(
    store, workspace, monkeypatch, published
):
    store.write_operator(AGENT, "Previous.", "alice")
    path = store.operator_path(AGENT)
    real = store.store.write_atomically

    def interrupt(target, text, **kwargs):
        if target == path:
            if published:
                real(target, text, **kwargs)
            raise SystemExit
        real(target, text, **kwargs)

    with monkeypatch.context() as crash:
        crash.setattr(store.store, "write_atomically", interrupt)
        with pytest.raises(SystemExit):
            store.write_operator(AGENT, "Updated.", "bob", reason="Updated procedure.")
    active = "Updated." if published else "Previous."
    assert store.read_operator(AGENT) == active
    history = store.operator_history(AGENT)
    assert history[0]["actor"] == ("bob" if published else "alice")
    assert bool(history[0]["stamp"])
    assert store.read_operator_version(AGENT, history[0]["stamp"])["text"] == active
    assert [entry["actor"] for entry in history] == (
        ["bob", "alice", ""] if published else ["alice", ""]
    )
    assert history == store.operator_history(AGENT)
    observed = store.read_view(AGENT)
    assert observed.readable and observed.text == active
    store.write_operator(AGENT, "After recovery.", "carol", written_from=observed.receipt)
    assert store.operator_history(AGENT)[1] == history[0]


def test_an_unconfirmed_save_cannot_claim_a_new_editor_or_a_restorable_version(
    store, workspace, monkeypatch
):
    store.write_operator(AGENT, "In force.", "alice")
    history = store.operator_history(AGENT)
    path = store.operator_path(AGENT)
    real = store.store.write_atomically

    def omit_fragment(target, text, **kwargs):
        if target != path:
            real(target, text, **kwargs)

    monkeypatch.setattr(store.store, "write_atomically", omit_fragment)
    with pytest.raises(store.ManifestError) as refused:
        store.write_operator(AGENT, "Not written.", "bob")
    assert refused.value.status_code == 409
    assert store.operator_history(AGENT) == history
    assert store.read_operator(AGENT) == "In force."


def test_a_restored_wording_does_not_revalidate_an_earlier_draft(store, workspace, monkeypatch):
    from robothor.engine import text_history

    moment = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(text_history, "now", lambda: moment)
    first = store.write_operator(AGENT, "First.", "alice")
    original_version = store.operator_history(AGENT)[0]["stamp"]
    store.write_operator(AGENT, "Second.", "bob", written_from=first["read_stamp"])
    restored = store.write_operator(AGENT, "First.", "bob", restored_from=original_version)
    before = store.operator_history(AGENT)

    with pytest.raises(store.ManifestError) as refused:
        store.write_operator(AGENT, "Stale.", "alice", written_from=first["read_stamp"])

    assert refused.value.status_code == 409
    assert store.read_operator(AGENT) == "First."
    assert store.operator_history(AGENT) == before
    assert first["read_stamp"] != restored["read_stamp"]
    store.write_operator(AGENT, "Reviewed.", "alice", written_from=restored["read_stamp"])
    assert store.read_operator(AGENT) == "Reviewed."


@pytest.mark.parametrize("original", [b"", b"From outside."])
def test_restored_file_bytes_do_not_revalidate_an_earlier_draft(store, workspace, original):
    path = store.operator_path(AGENT)
    if original:
        path.parent.mkdir(parents=True)
        path.write_bytes(original)
        before = path.stat().st_mtime_ns
    old = store.read_view(AGENT)
    assert old.readable
    old_text, old_receipt = old.text, old.receipt
    store.write_operator(AGENT, "Edited.", "alice", written_from=old_receipt)
    if original:
        path.write_bytes(original)
        os.utime(path, ns=(before, before))
    else:
        path.unlink()
    current = store.read_view(AGENT)
    assert current.readable and current.text == old_text

    with pytest.raises(store.ManifestError) as refused:
        store.write_operator(AGENT, "Stale.", "bob", written_from=old_receipt)

    assert refused.value.status_code == 409
    assert store.read_operator(AGENT) == old_text
    store.write_operator(AGENT, "Reviewed.", "bob", written_from=current.receipt)
    assert store.read_operator(AGENT) == "Reviewed."
