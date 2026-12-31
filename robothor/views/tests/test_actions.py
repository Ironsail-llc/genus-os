"""The action registry: who may do what, decided from the caller alone."""

from __future__ import annotations

import pytest

from robothor.rooms.access import Actor
from robothor.views.actions import ACTIONS, available, run_action
from robothor.views.errors import InvalidView, ViewForbidden

USER = "11111111-1111-4111-8111-111111111111"
TASK = {"type": "task", "id": "33333333-3333-4333-8333-333333333333"}


def actor(role, **over):
    return Actor(USER, role, "acme", **over)


def ids(role, ref_type="task"):
    return {a["id"] for a in available(actor(role), ref_type)}


def test_each_role_is_offered_what_it_may_do():
    assert ids("viewer") == {"open"}
    assert ids("member") == {"open", "task.update", "task.complete"}
    assert ids("user") == ids("member")
    assert ids("admin") == ids("owner") == ids("member") | {"task.approve", "task.reject"}
    assert ids("member", "person") == {"open", "person.edit"}
    assert ids("member", "company") == {"open", "company.edit"}
    assert ids("admin", "run") == {"open"}
    assert available(actor("admin", is_service=True), "task") == []


@pytest.mark.parametrize("name", sorted(set(ACTIONS) - {"open"}))
def test_a_viewer_and_a_service_are_refused_every_action(name):
    target = {"type": ACTIONS[name].targets[0], "id": TASK["id"]}
    for who in (
        actor("viewer"),
        actor("auditor"),
        actor("admin", is_service=True),
        actor("service"),
    ):
        with pytest.raises(ViewForbidden):
            run_action(who, name, target, {})


@pytest.mark.parametrize("name", ["task.approve", "task.reject"])
def test_a_member_cannot_decide_a_review(name):
    with pytest.raises(ViewForbidden):
        run_action(actor("member"), name, TASK, {"note": "x", "reason": "x"})


@pytest.mark.parametrize(
    ("name", "target", "given"),
    [
        ("task.delete", TASK, {}),
        ("open", TASK, {}),
        ("task.update", {"type": "person", "id": TASK["id"]}, {"title": "x"}),
        ("task.update", {"type": "task", "id": "1 OR 1=1"}, {"title": "x"}),
        ("task.update", {**TASK, "tenant": "other"}, {"title": "x"}),
        ("task.update", TASK, {"tenant_id": "other"}),
        ("task.update", TASK, {}),
        ("task.update", TASK, {"title": "   "}),
        ("task.update", TASK, {"status": "DONE"}),
        ("task.update", TASK, {"priority": "whatever"}),
        ("task.update", TASK, {"title": "a\x00b"}),
        ("task.update", TASK, {"title": 5}),
        ("task.update", TASK, {"due_at": "soon"}),
        ("task.update", TASK, ["title"]),
        ("company.edit", {**TASK, "type": "company"}, {"employees": -1}),
        ("company.edit", {**TASK, "type": "company"}, {"employees": True}),
        ("person.edit", {**TASK, "type": "person"}, {"do_not_contact": "yes"}),
        ("person.edit", {**TASK, "type": "person"}, {"email": "not an address"}),
        ("task.reject", TASK, {}),
    ],
)
def test_input_is_checked_against_the_registry(name, target, given):
    with pytest.raises(InvalidView):
        run_action(actor("admin"), name, target, given)


def test_the_server_says_what_to_confirm_and_what_to_ask():
    by_id = {a["id"]: a for a in available(actor("admin"), "task")}
    assert by_id["task.reject"]["confirm"]["title"]
    assert by_id["task.reject"]["style"] == "destructive"
    assert by_id["task.reject"]["input"][0]["required"] is True
    assert by_id["task.approve"]["when"] == {"field": "status", "in": ["REVIEW"]}
    assert "DONE" not in [o["value"] for o in by_id["task.update"]["input"][1]["options"]]
