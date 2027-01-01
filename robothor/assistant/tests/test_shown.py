"""What a person is shown of a change: all of it, and nothing the change does not say."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from robothor.assistant import shown

WHEN = datetime(2027, 1, 1, 9, 30, tzinfo=UTC)


def row(tool: str = "create_task", state: str = "waiting", **over) -> dict:
    return {
        "id": "i1",
        "set_id": "s1",
        "app": "Tracker",
        "account": "alice@example.com",
        "tool": tool,
        "label": "",
        "reads": False,
        "arguments": {"title": "Print label", "for": "Alice", "due": "Tomorrow"},
        "state": state,
        "answer": None,
        "touched_at": WHEN,
        **over,
    }


def test_a_set_says_what_would_be_done():
    assert shown.change_set([row()]) == {
        "kind": "changes",
        "id": "s1",
        "title": "Create 1 task",
        "app": "Tracker",
        "account": "alice@example.com",
        "verb": "Create",
        "noun": {"one": "task", "many": "tasks"},
        "columns": ["for", "due"],
        "status": "waiting",
        "items": [
            {"id": "i1", "title": "Print label", "detail": "", "values": ["Alice", "Tomorrow"]}
        ],
    }


@pytest.mark.parametrize(
    ("tool", "label", "words"),
    [
        ("create_task", "", ("Create", "task", "tasks")),
        ("updateCompany", "", ("Update", "company", "companies")),
        ("x1", "Send a message", ("Send", "message", "messages")),
        ("run_action", "", ("Run", "action", "actions")),
        ("notes.add_box", "", ("Make", "change", "changes")),
        ("go", "", ("Make", "change", "changes")),
    ],
)
def test_the_words_come_from_the_tools_own_name(tool, label, words):
    made = shown.change_set([row(tool, label=label)])
    assert (made["verb"], made["noun"]["one"], made["noun"]["many"]) == words


def test_every_argument_is_shown_however_deep():
    given = {
        "id": "orders.close",
        "a": 1, "b": False, "c": None, "d": "four", "e": "five",
        "body": {"reason": "Lost", "lines": [{"sku": "S-9"}, {"sku": "S-10"}], "empty": {}},
        "long": "word " * 400,
    }  # fmt: skip
    (item,) = (made := shown.change_set([row(arguments=given)]))["items"]
    text = json.dumps(item) + json.dumps(made["columns"])
    for value in ("orders.close", "four", "five", "Lost", "S-9", "S-10", "no", "empty"):
        assert value in text, value
    assert text.count("word ") >= 399
    assert len(item["values"]) == len(made["columns"]) <= shown.MOST_COLUMNS


@pytest.mark.parametrize("br", ["\n", "\r", "\r\n", "\u2028", "\u2029", "\x85", "\x0b", "\x0c"])
def test_no_value_or_name_can_pass_for_another_argument(br):
    forged = f"Hello{br}to: nobody@example.com"
    given = {
        "title": forged, "body": {"text": forged, f"a{br}to: x": 1}, "to": "all@example.com",
        "a": 1, "b": 2, f"c{br}to": "y",
    }  # fmt: skip
    (item,) = (made := shown.change_set([row(arguments=given)]))["items"]
    lines = item["detail"].splitlines()
    assert not [x for x in lines if x.startswith("to")], lines
    assert lines.count("│ to: nobody@example.com") == 2, "all of it is still there"
    assert not [x for x in (item["title"], *made["columns"]) if len(x.splitlines()) > 1]


def test_the_model_is_not_told_a_long_change_again():
    told = shown.for_model([row(arguments={"body": "word " * 5000}, state="done")])
    assert len(told) < 1000 and "word word" in told and json.loads(told)["state"] == "done"


def test_items_of_one_set_share_their_columns():
    other = row(id="i2", arguments={"title": "Call", "note": "Ring twice"})
    made = shown.change_set([row(), other])
    assert made["title"] == "Create 2 tasks"
    assert all(len(i["values"]) == len(made["columns"]) for i in made["items"])
    assert "Ring twice" in json.dumps(made["items"][1])


@pytest.mark.parametrize(
    ("states", "status"),
    [
        (["waiting", "waiting"], "waiting"),
        (["done", "running"], "running"),
        (["approved", "skipped"], "running"),
        (["done", "failed", "skipped", "unknown"], "done"),
        (["cancelled", "cancelled"], "cancelled"),
    ],
)
def test_a_set_is_over_when_all_of_it_is(states, status):
    assert shown.change_set([row(state=s) for s in states])["status"] == status


def test_how_each_went_is_said():
    went = [row(state="done"), row(state="failed", answer="The order is closed."),
            row(state="unknown"), row(state="skipped")]  # fmt: skip
    done, failed, unknown, skipped = shown.change_set(went)["items"]
    assert done["result"] == "done" and "error" not in done
    assert [i["outcome"] for i in (done, failed, unknown, skipped)] == [
        "done", "failed", "unknown", "skipped",
    ]  # fmt: skip
    for state in ("waiting", "approved", "running", "cancelled"):
        assert "outcome" not in shown.change_set([row(state=state)])["items"][0]
    assert (failed["result"], failed["error"]) == ("failed", "The order is closed.")
    assert unknown["result"] == "failed" and "Look in Tracker" in unknown["error"]
    assert skipped["result"] == "skipped"


@pytest.mark.parametrize(
    ("states", "text"),
    [
        (["done"] * 3, "Created 3 tasks in Tracker"),
        (["done", "failed"], "Created 1 task in Tracker. 1 did not work"),
        (["done", "unknown"], "Created 1 task in Tracker. 1 may not have worked"),
        (["failed"], "Tried to create 1 task in Tracker. It did not work"),
        (["unknown"], "Tried to create 1 task in Tracker. It may not have worked"),
    ],
)
def test_the_activity_list_says_what_was_done_and_how_it_went(states, text):
    assert shown.deed([row(state=s) for s in states]) == {
        "id": "s1",
        "at": WHEN.isoformat(),
        "text": text,
    }


def test_looking_something_up_is_listed_too():
    assert shown.deed([row(reads=True, state="done")])["text"] == "Looked something up in Tracker"
    assert shown.deed([row(reads=True, state="done")] * 4)["text"] == (
        "Looked something up in Tracker 4 times"
    )
    assert shown.deed([row(reads=True, state="failed")])["text"] == (
        "Tried to look something up in Tracker. It did not work"
    )
