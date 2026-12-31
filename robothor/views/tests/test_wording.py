"""What an assistant writes for a view, put in the contract's words.

Only where there is one thing it can mean. A filter is never dropped: one that
cannot be read stays as it was written, and the contract refuses it by name.
"""

from __future__ import annotations

import copy

import pytest

from robothor.rooms.access import Actor
from robothor.views.errors import InvalidView
from robothor.views.spec import COMPONENTS, LIVE_PROPS, apply_changes, validate_spec
from robothor.views.wording import example, tidy, tidy_changes

ADMIN = Actor("22222222-2222-4222-8222-222222222222", "admin", "acme")


def block(component="render_data_table", source="tasks", props=None, **params):
    return {
        "component": component,
        "source": {"name": source, "params": params},
        "props": props or {},
    }


def drawn(raw):
    """The one block as the server keeps it."""
    checked = validate_spec(ADMIN, {"version": 1, "title": "x", "blocks": tidy([raw])})
    return checked["blocks"][0]


def params(raw):
    return drawn(raw)["source"]["params"]


def test_what_is_already_right_is_left_alone():
    raw = [
        block(
            props={"columns": ["title"], "title": "Open"},
            filters=[{"field": "status", "op": "neq", "value": "DONE"}],
            sort=[{"field": "due_at", "dir": "desc"}],
            limit=5,
        ),
        {"component": "render_markdown", "props": {"content": "a", "columns": ["x"]}},
    ]
    before = copy.deepcopy(raw)
    assert tidy(raw) == before
    assert raw == before


@pytest.mark.parametrize("junk", [None, "x", 3, [None], ["x"], [{"source": 3}], [{"source": []}]])
def test_what_is_not_a_block_is_left_for_the_contract_to_refuse(junk):
    assert tidy(junk) == junk


def test_how_to_draw_may_be_given_beside_what_to_draw():
    got = drawn(block("render_task_board", columns=["title", "owner"], split="priority"))
    assert got["props"] == {"columns": ["title", "owner"], "split": "priority"}
    got = drawn(
        {"component": "render_data_table", "source": "tasks", "title": "Open", "columns": ["title"]}
    )
    assert got["props"] == {"title": "Open", "columns": ["title"]}


def test_columns_may_come_with_labels_or_as_fields():
    labelled = [{"field": "title", "label": "Task"}, {"key": "dueAt", "label": "Due", "width": 3}]
    assert drawn(block(props={"columns": labelled}))["props"]["columns"] == ["title", "due_at"]
    assert drawn(block(fields=["title"]))["props"]["columns"] == ["title"]


def test_a_source_among_the_props_is_the_source():
    raw = {"component": "render_data_table", "props": {"source": {"name": "tasks"}, "title": "T"}}
    assert drawn(raw)["source"]["name"] == "tasks"


def test_what_to_draw_may_be_given_beside_the_source_or_the_block():
    filters = [{"field": "status", "op": "eq", "value": "TODO"}]
    assert params({"component": "render_data_table", "source": "tasks", "filters": filters})[
        "filters"
    ]
    beside = {"component": "render_data_table", "source": {"name": "tasks", "filters": filters}}
    assert params(beside)["filters"] == filters


def test_two_different_answers_to_one_question_are_refused():
    raw = block(props={"columns": ["title"]}, columns=["owner"])
    with pytest.raises(InvalidView, match="columns"):
        drawn(raw)
    raw = block(filters=[{"field": "status", "op": "eq", "value": "TODO"}])
    raw["filters"] = [{"field": "priority", "op": "eq", "value": "high"}]
    with pytest.raises(InvalidView, match="filters"):
        drawn(raw)


def test_a_board_grouped_by_one_of_its_choices_is_split_by_it():
    got = drawn(block("render_task_board", group={"field": "priority", "measure": "count"}))
    assert got["props"]["split"] == "priority"
    assert "group" not in got["source"]["params"]
    assert "group" not in params(block("render_task_board", group="status"))
    for group in ({"field": "owner"}, {"field": "status", "measure": "sum", "of": "x"}):
        with pytest.raises(InvalidView, match="group"):
            drawn(block("render_task_board", group=group))


@pytest.mark.parametrize(
    ("given", "field", "direction"),
    [
        ([{"field": "due_at"}], "due_at", "asc"),
        ({"field": "dueAt", "direction": "DESC"}, "due_at", "desc"),
        ("-priority", "priority", "desc"),
        ("due date desc", "due_at", "desc"),
        ([{"field": "title", "order": "ascending"}], "title", "asc"),
        # An age runs the other way from the day it counts from.
        ([{"field": "ageDays", "dir": "desc"}], "created_at", "asc"),
        ([{"field": "age"}], "created_at", "desc"),
    ],
)
def test_a_sort_is_read_as_it_was_meant(given, field, direction):
    assert params(block(sort=given))["sort"] == [{"field": field, "dir": direction}]


@pytest.mark.parametrize(
    ("source", "given", "key"),
    [
        ("people", "jobTitle", "job_title"),
        ("people", "job title", "job_title"),
        ("people", "companyName", "company"),
        ("people", "phone number", "phone"),
        ("companies", "website", "domain"),
        ("tasks", "personId", "person"),
        ("tasks", "assignee", "owner"),
        ("tasks", "due", "due_at"),
        ("tasks", "ageDays", "created_at"),
        ("agents", "failures", "failures_7d"),
        ("runs", "Started by", "trigger"),
        ("workspaces", "name", "title"),
    ],
)
def test_a_column_may_be_spelt_the_common_way(source, given, key):
    assert drawn(block(source=source, props={"columns": [given]}))["props"]["columns"] == [key]


def test_a_spelling_that_could_be_two_fields_is_refused():
    with pytest.raises(InvalidView, match="'date'"):
        drawn(block(props={"columns": ["date"]}))


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ([{"field": "jobTitle", "op": "=", "value": "x"}], [("job_title", "eq", "x")]),
        ([{"field": "company", "value": "Acme"}], [("company", "eq", "Acme")]),
        ({"company": "Acme"}, [("company", "eq", "Acme")]),
        ({"field": "company", "op": "eq", "value": "Acme"}, [("company", "eq", "Acme")]),
        ({"job_title": ["a", "b"]}, [("job_title", "in", ["a", "b"])]),
        ([{"field": "city", "op": "in", "value": "Oslo"}], [("city", "in", ["Oslo"])]),
        (
            [{"field": "city", "op": "not_in", "value": ["a", "b"]}],
            [("city", "neq", "a"), ("city", "neq", "b")],
        ),
        ([{"field": "city", "op": "not in", "value": "a"}], [("city", "neq", "a")]),
        ([{"field": "email", "op": "is_not_null"}], [("email", "is_null", False)]),
        ([{"field": "do_not_contact", "op": "eq", "value": "true"}],
         [("do_not_contact", "eq", True)]),
    ],
)  # fmt: skip
def test_a_filter_that_can_mean_one_thing_is_kept_as_that(given, kept):
    got = params(block(source="people", filters=given))["filters"]
    assert [(f["field"], f["op"], f["value"]) for f in got] == kept


def test_a_choice_may_be_given_in_any_case():
    got = params(block(source="runs", filters=[{"field": "status", "op": "eq", "value": "FAILED"}]))
    assert got["filters"][0]["value"] == "failed"


def test_a_choice_may_be_given_by_its_label():
    got = params(
        block(filters=[{"field": "status", "op": "in", "value": ["To do", "in progress"]}])
    )
    assert got["filters"][0]["value"] == ["TODO", "IN_PROGRESS"]


@pytest.mark.parametrize(
    ("item", "words"),
    [
        ({"field": "status", "op": "eq", "value": "open"}, ("status", "TODO", "DONE")),
        ({"field": "priority", "op": "in", "value": ["high", "asap"]}, ("asap", "urgent")),
        ({"field": "ageDays", "op": "gt", "value": 7}, ("ageDays", "created_at")),
        ({"field": "companyId", "op": "eq", "value": "Acme Clinic"}, ("company_id", "company")),
        ({"field": "shoe size", "op": "eq", "value": 9}, ("shoe size", "title")),
        ({"field": "title", "op": "sounds_like", "value": "x"}, ("title", "contains")),
        ({"field": "title", "op": "eq", "value": "x", "not": True}, ("not",)),
        ("status = open", ("filter",)),
        ({"field": "title", "remove": True}, ("remove",)),
    ],
)
def test_a_filter_is_never_dropped_or_guessed(item, words):
    with pytest.raises(InvalidView) as refused:
        drawn(block(filters=[item]))
    assert all(word in str(refused.value) for word in words)


def test_every_fault_is_said_at_once():
    bad = block(
        props={"columns": ["nope", "title", "nada"], "colour": "red"},
        filters=[
            {"field": "shoe", "op": "eq", "value": 1},
            {"field": "status", "op": "eq", "value": "open"},
        ],
        sort=[{"field": "body", "dir": "asc"}],
        limit=9999,
    )
    other = block("render_bar_chart", "people")
    with pytest.raises(InvalidView) as refused:
        validate_spec(ADMIN, {"version": 1, "title": "x", "blocks": [bad, other]})
    text = str(refused.value)
    for word in ("nope", "nada", "colour", "shoe", "'open'", "body", "limit", "b1", "b2", "group"):
        assert word in text
    assert refused.value.blocks == (("render_data_table", "tasks"), ("render_bar_chart", "people"))
    assert text.count("in_progress".upper()) == 1


@pytest.mark.parametrize("component", sorted(set(LIVE_PROPS) | {"render_form", "render_markdown"}))
@pytest.mark.parametrize("source", ["people", "tasks", "agents", "nowhere", ""])
def test_the_example_of_a_component_is_itself_valid(component, source):
    shown = example(component, source)
    if component == "render_form":
        shown = {**shown, "props": {**shown["props"]}}
        shown["props"]["target"] = {"type": "task", "id": "33333333-3333-4333-8333-333333333333"}
    assert component in COMPONENTS
    assert validate_spec(ADMIN, {"version": 1, "title": "x", "blocks": [shown]})


# ─── changing a view ─────────────────────────────────────────────────────


@pytest.fixture
def current():
    first = block(
        source="people",
        props={"columns": ["name", "company"]},
        filters=[{"field": "company", "op": "eq", "value": "Acme"}],
    )
    return validate_spec(ADMIN, {"version": 1, "title": "x", "blocks": [first]})


def changed(current, *blocks):
    return apply_changes(ADMIN, current, blocks=tidy_changes(current, list(blocks))[0])["blocks"]


def narrowed(current, filters):
    """The filters after a change, and the fields of those kept unasked."""
    change = [{"id": "b1", "source": {"params": {"filters": filters}}}]
    blocks, kept = tidy_changes(current, change)
    out = apply_changes(ADMIN, current, blocks=blocks)["blocks"][0]["source"]["params"]["filters"]
    return [(f["field"], f["op"], f["value"]) for f in out], kept


def test_a_filter_is_added_to_the_ones_there(current):
    """ "Only the nurses", said of the people at Acme, is not every nurse."""
    acme = ("company", "eq", "Acme")
    nurse = {"field": "jobTitle", "op": "eq", "value": "Nurse"}
    assert narrowed(current, [nurse]) == ([acme, ("job_title", "eq", "Nurse")], ["company"])
    both = [{"field": "company", "op": "eq", "value": "Acme"}, nurse]
    assert narrowed(current, both) == ([acme, ("job_title", "eq", "Nurse")], [])


def test_a_filter_on_the_same_field_takes_the_place_of_the_old(current):
    other = [{"field": "company", "op": "eq", "value": "Other"}]
    assert narrowed(current, other) == ([("company", "eq", "Other")], [])


def test_a_filter_goes_when_it_is_said_to_go(current):
    nurse = {"field": "job_title", "op": "eq", "value": "Nurse"}
    gone = [{"field": "Company", "remove": True}, nurse]
    assert narrowed(current, gone) == ([("job_title", "eq", "Nurse")], [])
    assert narrowed(current, []) == narrowed(current, None) == ([], [])


def test_the_same_records_drawn_another_way_keep_their_filters(current):
    by_title = {"name": "people", "params": {"group": "jobTitle"}}
    change = {"id": "b1", "component": "render_pie_chart", "source": by_title}
    blocks, kept = tidy_changes(current, [change])
    [got] = apply_changes(ADMIN, current, blocks=blocks)["blocks"]
    assert got["component"] == "render_pie_chart" and kept == ["company"]
    assert [f["value"] for f in got["source"]["params"]["filters"]] == ["Acme"]


def test_another_source_starts_without_the_old_filters(current):
    change = {"id": "b1", "source": {"name": "tasks", "params": {"filters": {"status": "TODO"}}}}
    blocks, kept = tidy_changes(current, [change])
    assert kept == [] and len(blocks[0]["source"]["params"]["filters"]) == 1


def test_a_change_is_read_with_the_block_it_changes(current):
    [got] = changed(
        current,
        {"id": "b1", "source": {"params": {"columns": ["name", "jobTitle"], "sort": "last name"}}},
    )
    assert got["props"]["columns"] == ["name", "job_title"]
    assert got["source"]["params"]["sort"] == [{"field": "last_name", "dir": "asc"}]
    assert got["source"]["params"]["filters"][0]["value"] == "Acme"


def test_how_to_draw_alone_is_read_with_the_blocks_own_source(current):
    [got] = changed(current, {"id": "b1", "props": {"columns": ["name", "jobTitle", "mobile"]}})
    assert got["props"]["columns"] == ["name", "job_title", "phone"]
    [got] = changed(current, {"id": "b1", "columns": ["name"]})
    assert got["props"]["columns"] == ["name"]
    assert got["source"]["params"]["filters"][0]["value"] == "Acme"


def test_null_still_removes_a_key(current):
    [got] = changed(current, {"id": "b1", "source": {"params": {"filters": None}}})
    assert got["source"]["params"]["filters"] == []


def test_a_new_block_is_read_as_a_new_one(current):
    got = changed(
        current, {"component": "render_pie_chart", "source": "people", "group": "company"}
    )
    assert [b["id"] for b in got] == ["b1", "b2"]
    assert got[1]["source"]["params"]["group"] == {"measure": "count", "field": "company"}
