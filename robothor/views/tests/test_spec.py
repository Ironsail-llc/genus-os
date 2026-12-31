"""The view contract: what a view may contain, and what is refused by name."""

from __future__ import annotations

import copy

import pytest

from robothor.rooms.access import Actor
from robothor.views.errors import InvalidView, ViewForbidden
from robothor.views.spec import apply_changes, validate_spec

MEMBER = Actor("11111111-1111-4111-8111-111111111111", "member", "acme")
ADMIN = Actor("22222222-2222-4222-8222-222222222222", "admin", "acme")


def table(**over):
    block = {
        "id": "b1",
        "component": "render_data_table",
        "source": {
            "name": "tasks",
            "params": {
                "filters": [{"field": "status", "op": "eq", "value": "TODO"}],
                "sort": [{"field": "created_at", "dir": "desc"}],
                "search": "",
                "limit": 50,
                "offset": 0,
            },
        },
        "props": {"columns": ["title", "status"]},
        "actions": ["task.complete", "open"],
    }
    block.update(over)
    return block


def spec(*blocks, **over):
    return {"version": 1, "title": "Open tasks", "blocks": list(blocks or [table()]), **over}


def test_the_contract_example_is_valid():
    out = validate_spec(MEMBER, spec())
    assert out["title"] == "Open tasks"
    assert out["blocks"][0]["source"]["name"] == "tasks"
    assert out["blocks"][0]["actions"] == ["task.complete", "open"]


def test_an_edition_block_is_a_valid_static_block_and_gets_an_id():
    out = validate_spec(
        MEMBER,
        spec(
            {"component": "render_markdown", "props": {"content": "# Hello"}},
            {"component": "render_metric_card", "props": {"title": "Open", "value": 3}},
        ),
    )
    assert [b["id"] for b in out["blocks"]] == ["b1", "b2"]


def test_the_input_is_not_changed():
    given = spec()
    before = copy.deepcopy(given)
    validate_spec(MEMBER, given)
    assert given == before


@pytest.mark.parametrize(
    ("bad", "words"),
    [
        (spec(version=2), "version"),
        (spec(html="<b>"), "html"),
        ({"version": 1, "title": "x", "blocks": []}, "blocks"),
        (spec(table(component="render_everything")), "render_everything"),
        (spec(table(component="render_memory_search")), "render_memory_search"),
        (spec(table(), table()), "b1"),
        (spec(table(id="../x")), "id"),
        (spec(table(onClick="x")), "onClick"),
        (spec(table(props={"rows": [], "columns": ["title"]})), "rows"),
        (spec(table(props={"columns": ["password_hash"]})), "password_hash"),
        (spec(table(source={"name": "vault", "params": {}})), "vault"),
        (spec(table(source={"name": "tasks", "params": {}, "sql": "x"})), "sql"),
        (spec(table(source={"name": "tasks", "params": {"where": "1=1"}})), "where"),
        (spec(table(actions=["task.delete"])), "task.delete"),
        (spec(table(actions=["person.edit"])), "person.edit"),
        (spec({"component": "render_data_table", "props": {}}), "rows"),
        (
            spec({"component": "render_bar_chart", "source": {"name": "tasks"}, "props": {}}),
            "group",
        ),
        (
            spec({"component": "render_task_board", "source": {"name": "people"}, "props": {}}),
            "people",
        ),
    ],
)
def test_what_is_not_in_the_contract_is_refused_by_name(bad, words):
    with pytest.raises(InvalidView) as refused:
        validate_spec(MEMBER, bad)
    assert words in str(refused.value)


def test_one_number_is_not_the_first_of_several():
    by_status = {"name": "tasks", "params": {"group": {"field": "status"}}}
    with pytest.raises(InvalidView, match="render_metric_grid"):
        validate_spec(MEMBER, spec({"component": "render_metric_card", "source": by_status}))
    alone = {"name": "companies", "params": {"group": {"measure": "sum", "of": "employees"}}}
    assert validate_spec(MEMBER, spec({"component": "render_metric_card", "source": alone}))


def test_days_are_not_cut_off_at_the_usual_page():
    """In date order, so a short page would hold the oldest and not say so."""
    days = {"name": "tasks", "params": {"group": {"field": "created_at", "bucket": "day"}}}
    out = validate_spec(MEMBER, spec({"component": "render_line_chart", "source": days}))
    assert out["blocks"][0]["source"]["params"]["limit"] == 200


def test_a_source_for_admins_cannot_be_put_in_a_view_by_a_member():
    runs = spec(table(source={"name": "runs"}, props={"columns": ["agent"]}, actions=["open"]))
    with pytest.raises(ViewForbidden):
        validate_spec(MEMBER, runs)
    assert validate_spec(ADMIN, runs)


def test_a_form_names_a_known_action_and_a_matching_record():
    task = "33333333-3333-4333-8333-333333333333"
    form = {
        "component": "render_form",
        "props": {"action": "task.update", "target": {"type": "task", "id": task}},
    }
    assert validate_spec(MEMBER, spec(form))["blocks"][0]["props"]["action"] == "task.update"
    wrong = {**form, "props": {"action": "task.update", "target": {"type": "person", "id": task}}}
    with pytest.raises(InvalidView):
        validate_spec(MEMBER, spec(wrong))


def test_titles_are_plain_text():
    out = validate_spec(MEMBER, spec(title="[RENDER:x]<script>\x1b[31m"))
    assert "<" not in out["title"] and "[" not in out["title"] and "\x1b" not in out["title"]


def test_a_view_has_a_size_limit():
    big = {"component": "render_markdown", "props": {"content": "x" * 19_000}}
    with pytest.raises(InvalidView):
        validate_spec(MEMBER, spec(*[big] * 20))


def test_changes_go_by_block_id():
    current = validate_spec(
        MEMBER,
        spec(table(), {"id": "note", "component": "render_markdown", "props": {"content": "a"}}),
    )
    out = apply_changes(
        MEMBER,
        current,
        title="Mine",
        blocks=[
            {
                "id": "b1",
                "source": {"params": {"search": "price"}},
                "props": {"columns": ["title", "due_at"]},
            },
            {
                "id": "count",
                "component": "render_metric_card",
                "source": {"name": "tasks"},
                "props": {"title": "Tasks"},
            },
        ],
        remove=["note"],
    )
    assert out["title"] == "Mine"
    assert [b["id"] for b in out["blocks"]] == ["b1", "count"]
    first = out["blocks"][0]
    assert first["source"]["params"]["search"] == "price"
    assert first["source"]["params"]["filters"] == [
        {"field": "status", "op": "eq", "value": "TODO"}
    ]
    assert first["props"]["columns"] == ["title", "due_at"]


def test_changing_a_block_that_is_not_there_is_refused():
    current = validate_spec(MEMBER, spec())
    with pytest.raises(InvalidView, match="nope"):
        apply_changes(MEMBER, current, remove=["nope"])
    with pytest.raises(InvalidView, match="nope"):
        apply_changes(MEMBER, current, blocks=[{"id": "nope", "props": {"columns": ["title"]}}])
