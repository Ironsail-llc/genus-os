"""Reassigning, expiry, proposing again, group review, and two people at once."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from robothor.decisions.tests.conftest import envelope

pytestmark = pytest.mark.integration

OP = "operator:tester"


def soon(hours: float) -> datetime:
    return datetime.now(UTC) + timedelta(hours=hours)


# ─── owner, backup, due date ─────────────────────────────────────────────


def test_reassign_sets_owner_backup_and_due_date(db, decisions, seed):
    action = seed.action()
    due = soon(3)
    row = decisions.assign(
        "action", action, OP, owner={"user_id": db.dana}, backup={"user_id": db.owen}, due_at=due
    )
    assert (row["owner_user_id"], row["backup_user_id"]) == (db.dana, db.owen)
    assert abs(row["due_at"] - due) < timedelta(seconds=1)
    again = decisions.assign("action", action, OP, owner={"role": "owner"})
    assert (again["owner_user_id"], again["owner_role"]) == (None, "owner")
    assert again["backup_user_id"] == db.owen, "what was not named is kept"


def test_an_owner_must_be_able_to_decide(db, decisions, seed):
    from robothor.decisions.store import Refused

    action = seed.action()
    for who in (db.alice, db.vera, db.olga):
        with pytest.raises(Refused):
            decisions.assign("action", action, OP, owner={"user_id": who})
    with pytest.raises(Refused):
        decisions.assign("action", action, OP, owner={"role": "member"})
    assert decisions.get("action", action)["owner_role"] == "admin"


def test_the_due_date_is_before_the_item_expires(decisions, seed):
    from robothor.decisions.store import Refused

    action = seed.action(expires="2 hours")
    for due in (soon(3), soon(-1)):
        with pytest.raises(Refused):
            decisions.assign("action", action, OP, due_at=due)


def test_two_people_reassigning_from_the_same_view_do_not_overwrite(db, decisions, seed):
    from robothor.operations.store import Conflict

    action = seed.action()
    rev = decisions.get("action", action)["rev"]

    def take(user):
        try:
            decisions.assign("action", action, OP, owner={"user_id": user}, expected_rev=rev)
            return user
        except Conflict:
            return None

    with ThreadPoolExecutor(2) as pool:
        won = [u for u in pool.map(take, (db.dana, db.owen)) if u]
    assert len(won) == 1
    assert decisions.get("action", action)["owner_user_id"] == won[0]


def test_another_tenants_item_cannot_be_reassigned(db, seed):
    from robothor.decisions.store import Decisions, NotFound

    action = seed.action()
    with pytest.raises(NotFound):
        Decisions(db.other).assign("action", action, OP, owner={"role": "owner"})


# ─── expiry ──────────────────────────────────────────────────────────────


def test_expired_items_stay_findable_with_a_reason(decisions, seed):
    gone = {
        seed.action(expires="-1 minute"),
        seed.question(expires="-1 minute"),
        seed.approval(expires="-1 minute"),
    }
    assert decisions.page()["total"] == 0
    page = decisions.page(state="expired")
    assert {r["id"] for r in page["rows"]} == gone
    assert all(r["state"] == "expired" and r["reason"] for r in page["rows"])
    assert decisions.counts()["expired"] == 3


def test_an_expired_approval_can_never_be_approved(db, seed):
    from robothor.engine.approvals import ApprovalDecision, decide_approval, decide_approval_by_id
    from robothor.operations.store import Conflict, Operations

    action, approval = seed.action(expires="-1 second"), seed.approval(expires="-1 second")
    ops = Operations(db.tenant)
    with pytest.raises(Conflict):
        ops.decide(action, True, OP)
    # Before the sweep stamped it: still pending in the table, already too late.
    assert not decide_approval_by_id(
        approval, ApprovalDecision.APPROVED, decided_by=OP, tenant_id=db.tenant
    )
    db.cur.execute("SELECT run_id, step_id FROM workflow_approvals WHERE id = %s", (approval,))
    run_id, step_id = db.cur.fetchone()
    assert not decide_approval(
        str(run_id), step_id, ApprovalDecision.APPROVED, decided_by=OP, tenant_id=db.tenant
    )
    assert ops.claim_action() is None


def test_dismissing_puts_an_expired_item_away_and_keeps_the_row(db, decisions, seed):
    from robothor.operations.store import Conflict, Operations

    action = seed.action(expires="-1 minute")
    decisions.dismiss("action", action, OP)
    assert decisions.page(state="expired")["total"] == 0
    assert Operations(db.tenant).get_action(action)["status"] == "review"
    with pytest.raises(Conflict):
        decisions.dismiss("action", seed.action(), OP)


def test_proposing_again_makes_a_new_undecided_item_once(db, decisions, seed):
    from robothor.operations.store import Operations

    action = seed.action(
        payload={"title": "Again"}, expires="-1 minute", renewable=True, groupable=True
    )
    with ThreadPoolExecutor(2) as pool:
        made = set(pool.map(lambda _: decisions.renew(action, OP), range(2)))
    assert len(made) == 1
    fresh = Operations(db.tenant).get_action(made.pop())
    old = Operations(db.tenant).get_action(action)
    assert fresh["id"] != old["id"]
    assert (fresh["status"], fresh["payload"]) == ("review", old["payload"])
    assert (fresh["renewable"], fresh["groupable"]) == (True, True)
    assert fresh["approved_hash"] is None
    assert fresh["expires_at"] > datetime.now(UTC)
    assert old["status"] == "review"
    assert decisions.page(state="expired")["total"] == 0
    assert [r["id"] for r in decisions.page()["rows"]] == [str(fresh["id"])]


def test_only_what_says_so_can_be_proposed_again(decisions, seed):
    from robothor.decisions.store import Refused

    for action in (seed.action(expires="-1 minute"), seed.action(renewable=True)):
        with pytest.raises(Refused):
            decisions.renew(action, OP)


# ─── two people, one item ────────────────────────────────────────────────


def test_two_people_deciding_one_action(db, seed):
    from robothor.operations.store import Conflict, Operations

    action = seed.action()

    def decide(args):
        approved, who = args
        try:
            Operations(db.tenant).decide(action, approved, who)
            return who
        except Conflict:
            return None

    with ThreadPoolExecutor(2) as pool:
        won = [w for w in pool.map(decide, [(True, "operator:a"), (False, "operator:b")]) if w]
    assert len(won) == 1
    assert Operations(db.tenant).get_action(action)["decided_by"] == won[0]


@pytest.mark.parametrize("verb", ["approve", "reject", "answer", "resolve"])
def test_two_people_deciding_one_task(db, seed, verb):
    from robothor.crm import dal

    task = seed.task(status="IN_PROGRESS" if verb == "resolve" else "REVIEW", question="Which?")

    def act(who):
        t = db.tenant
        return {
            "approve": lambda: dal.approve_task(task, "Looks right", who, tenant_id=t),
            "reject": lambda: dal.reject_task(task, "Not yet", who, tenant_id=t),
            "answer": lambda: dal.answer_question(
                task, "The second", who, only_if_waiting=True, tenant_id=t
            ),
            "resolve": lambda: dal.resolve_task(
                task, "Done", agent_id=who, tenant_id=t, by_operator=True
            ),
        }[verb]()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(act, (db.dana, db.owen)))
    assert sum(r is True for r in results) == 1, results
    db.cur.execute("SELECT count(*) FROM crm_task_history WHERE task_id = %s", (task,))
    assert db.cur.fetchone()[0] == 1


# ─── group review ────────────────────────────────────────────────────────


def test_a_group_is_previewed_then_decided_item_by_item(db, decisions, seed):
    from robothor.operations.store import Operations

    group = "action:acme.note"
    good = [seed.action(groupable=True) for _ in range(3)]
    late = seed.action(groupable=True, expires="-1 second")
    decided = seed.action(groupable=True)
    Operations(db.tenant).decide(decided, False, "operator:other")
    single = seed.action()
    other = seed.action("acme.other", groupable=True)
    chosen = [*good, late, decided, single, other]

    preview = {r["id"]: r for r in decisions.preview_group(group, chosen)}
    assert {i for i, r in preview.items() if r["ok"]} == set(good)
    assert all(preview[i]["message"] for i in (late, decided, single, other))

    results = {r["id"]: r for r in decisions.decide_group(group, chosen, True, OP)}
    assert {i for i, r in results.items() if r["settled"]} == set(good)
    ops = Operations(db.tenant)
    assert {ops.get_action(i)["status"] for i in good} == {"approved"}
    assert [ops.get_action(i)["status"] for i in (late, decided, single, other)] == [
        "review",
        "rejected",
        "review",
        "review",
    ]


def test_what_was_decided_after_the_preview_is_reported_and_not_changed(db, decisions, seed):
    from robothor.operations.store import Operations

    a, b = seed.action(groupable=True), seed.action(groupable=True)
    assert all(r["ok"] for r in decisions.preview_group("action:acme.note", [a, b]))
    Operations(db.tenant).decide(a, False, "operator:other")
    results = {
        r["id"]: r["settled"] for r in decisions.decide_group("action:acme.note", [a, b], True, OP)
    }
    assert results == {a: False, b: True}
    assert Operations(db.tenant).get_action(a)["status"] == "rejected"


@pytest.mark.parametrize("kind", ["sales.email", "room.email"])
def test_a_send_is_never_decided_in_a_group_even_when_declared(decisions, seed, kind):
    action = seed.action(kind, {"subject": "Hello"}, groupable=True)
    assert decisions.get("action", action)["groupable"] is False
    assert not decisions.decide_group(f"action:{kind}", [action], True, OP)[0]["settled"]


def test_practice_and_other_tenants_are_refused_in_a_group(db, decisions, seed):
    from robothor.decisions.store import Decisions

    practice = seed.action("acme.act", envelope("observe"), groupable=True)
    mine = seed.action(groupable=True)
    assert not decisions.decide_group("action:acme.reply", [practice], True, OP)[0]["settled"]
    result = Decisions(db.other).decide_group("action:acme.note", [mine], True, OP)
    assert result[0]["settled"] is False
    assert decisions.get("action", mine)["state"] == "open"


def test_a_group_request_is_bounded(decisions):
    from robothor.decisions.store import MAX_GROUP, Refused

    with pytest.raises(Refused):
        decisions.decide_group("action:acme.note", [str(n) for n in range(MAX_GROUP + 1)], True, OP)
