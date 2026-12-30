"""The one decisions listing: what is in it, whose it is, and true totals."""

from __future__ import annotations

import pytest

from robothor.decisions.tests.conftest import Seed, envelope

pytestmark = pytest.mark.integration


def ids(page) -> set[str]:
    return {row["id"] for row in page["rows"]}


def test_every_kind_that_waits_on_a_person_is_listed(decisions, seed):
    waiting = {seed.action(), seed.question(), seed.approval(), seed.task()}
    page = decisions.page()
    assert ids(page) == waiting
    assert page["total"] == 4
    assert {r["kind"] for r in page["rows"]} == {"action", "question", "workflow", "task"}
    assert all(r["state"] == "open" for r in page["rows"])


def test_a_task_that_does_not_wait_on_a_person_is_not_a_decision(decisions, seed):
    seed.task(human=False)
    seed.task(status="DONE")
    assert decisions.page()["total"] == 0


def test_a_dismissed_suggestion_is_not_a_decision(db, decisions, seed):
    """``rooms.dal.dismiss_suggestion`` resolves the task and leaves its status."""
    task = seed.task(status="TODO")
    assert ids(decisions.page()) == {task}
    db.cur.execute(
        "UPDATE crm_tasks SET resolved_at = now(), resolution = 'dismissed' WHERE id = %s", (task,)
    )
    assert decisions.page()["total"] == 0
    assert one(decisions, "task", task)["state"] == "done"


def test_a_reopened_task_that_asks_again_is_a_decision(db, decisions, seed):
    """Reopening leaves ``resolved_at`` from the first time it was finished."""
    from robothor.crm import dal

    task = seed.task(status="IN_PROGRESS")
    assert dal.resolve_task(task, "Done", tenant_id=db.tenant, by_operator=True) is True
    assert decisions.page()["total"] == 0
    dal.update_task(task, status="TODO", tenant_id=db.tenant)
    assert ids(decisions.page()) == {task}


def test_the_expired_list_is_the_last_ninety_days(decisions, seed):
    recent = seed.action(created="-90 days", expires="-89 days")
    old = seed.action(created="-100 days", expires="-91 days")
    assert ids(decisions.page(state="expired")) == {recent}
    assert decisions.counts()["expired"] == 1
    assert one(decisions, "action", old)["state"] == "expired", "a link still finds it"


def test_more_than_a_hundred_are_counted_and_paged_without_a_gap(decisions, seed):
    made = {seed.action() for _ in range(130)}
    made |= {seed.question() for _ in range(5)}
    first = decisions.page(limit=100)
    second = decisions.page(limit=100, offset=100)
    assert first["total"] == second["total"] == 135
    assert len(first["rows"]) == 100
    assert not ids(first) & ids(second)
    assert ids(first) | ids(second) == made
    assert decisions.counts()["open"] == 135


def test_groups_carry_their_own_counts(decisions, seed):
    for _ in range(3):
        seed.action("acme.note", groupable=True)
    seed.action("acme.other")
    seed.question()
    groups = {g["key"]: g for g in decisions.page(limit=1)["groups"]}
    assert groups["action:acme.note"]["count"] == 3
    assert groups["action:acme.note"]["groupable"] is True
    assert groups["action:acme.other"]["groupable"] is False
    assert groups["question:assistant"]["count"] == 1
    assert decisions.page(group="action:acme.note")["total"] == 3


def test_a_group_is_never_split_by_another_across_pages(decisions, seed):
    for hours in (1, 5, 9):
        seed.action("acme.note", expires=f"{hours} hours")
        seed.action("acme.other", expires=f"{hours + 1} hours")
    keys = [r["group_key"] for r in decisions.page()["rows"]]
    assert keys == ["action:acme.note"] * 3 + ["action:acme.other"] * 3


def test_search_reads_what_the_item_is_about(decisions, seed):
    found = seed.task("Confirm the price list")
    seed.task("Call the vendor back")
    assert ids(decisions.page(q="price")) == {found}
    assert decisions.page(q="100%_")["total"] == 0


# ─── practice mode ───────────────────────────────────────────────────────


def test_practice_proposals_are_activity_and_not_decisions(decisions, seed):
    practice = {seed.practice() for _ in range(3)} | {seed.practice(expires="-1 hour")}
    real = seed.action("acme.act", envelope("assisted"))
    assert ids(decisions.page()) == {real}
    assert decisions.counts()["open"] == 1
    listed = decisions.page(state="practice")
    assert ids(listed) == practice
    assert decisions.counts()["practice"] == 4
    assert decisions.page(state="expired")["total"] == 0


@pytest.mark.parametrize(
    "payload",
    [
        {"mode": "observe", "title": "Not an envelope"},
        {"mode": "observe", "plugin": "", "payload": {}},
        {"mode": "observe", "plugin": 7, "payload": {}},
        {"mode": ["observe"], "plugin": "acme-plugin", "payload": {}},
        {"mode": "Observe", "plugin": "acme-plugin", "payload": {}},
    ],
)
def test_only_a_marked_envelope_is_practice(decisions, seed, payload):
    from robothor.operations.practice import is_practice

    action = seed.action("acme.act", payload)
    assert is_practice(payload) is False
    assert ids(decisions.page()) == {action}


def test_the_old_listing_leaves_practice_out_too(db, seed):
    from robothor.operations.store import Operations

    seed.practice()
    real = seed.action()
    assert [str(r["id"]) for r in Operations(db.tenant).list_review()] == [real]


def test_a_person_cannot_decide_a_practice_proposal_but_its_policy_can(db, seed):
    from robothor.operations.store import Conflict, Operations

    ops = Operations(db.tenant)
    action = seed.action("acme.act", envelope("observe"), proposed_by="acme-plugin")
    with pytest.raises(Conflict):
        ops.decide(action, True, f"operator:{db.dana}")
    assert ops.get_action(action)["status"] == "review"
    ops.decide(action, False, "policy:acme-plugin:3")


# ─── whose it is ─────────────────────────────────────────────────────────


def one(decisions, kind, item):
    return decisions.get(kind, item)


def test_default_owners(db, decisions, seed):
    asked = one(decisions, "question", seed.question(user=db.dana))
    assert asked["owner_user_id"] == db.dana
    assert asked["backup_role"] == "admin"
    # A member cannot answer an agent's question, so it is not theirs.
    member = one(decisions, "question", seed.question(user=db.alice))
    assert (member["owner_user_id"], member["owner_role"]) == (None, "admin")
    assert member["backup_role"] == "owner"
    task = one(decisions, "task", seed.task(assignee=db.owen))
    assert task["owner_user_id"] == db.owen
    nobody = one(decisions, "workflow", seed.approval())
    assert nobody["owner_role"] == "admin"


def test_mine_and_unassigned(db, decisions, seed):
    mine = seed.task(assignee=db.dana)
    seed.task(assignee=db.owen)
    free = seed.approval()
    assert ids(decisions.page(owner="mine", user_id=db.dana)) == {mine}
    assert ids(decisions.page(owner="unassigned")) == {free}
    counts = decisions.counts(user_id=db.dana)
    assert (counts["open"], counts["mine"], counts["unassigned"]) == (3, 1, 1)


def test_an_owner_whose_account_is_closed_leaves_it_unassigned(db, decisions, seed):
    task = seed.task(assignee=db.dana)
    db.cur.execute("UPDATE user_accounts SET status = 'disabled' WHERE id = %s", (db.dana,))
    row = one(decisions, "task", task)
    assert (row["owner_user_id"], row["owner_role"]) == (None, "admin")


def test_another_tenant_sees_none_of_it(db, seed):
    from robothor.decisions.store import Decisions

    action, task = seed.action(), seed.task()
    other = Decisions(db.other)
    assert other.page()["total"] == 0
    assert other.get("action", action) is None
    assert other.get("task", task) is None
    theirs = Seed(db, db.other).action()
    assert ids(other.page()) == {theirs}


def test_the_new_tables_are_closed_to_another_tenant(db):
    db.cur.execute(
        "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
        "WHERE relname IN ('decision_owners', 'decision_notices', 'decision_settings')"
    )
    assert sorted(db.cur.fetchall()) == [
        ("decision_notices", True, True),
        ("decision_owners", True, True),
        ("decision_settings", True, True),
    ]
