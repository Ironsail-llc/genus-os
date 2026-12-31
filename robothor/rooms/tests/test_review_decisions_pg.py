"""Review lists on real PostgreSQL: long lists, and decisions after a draft was approved.

- A list of more than one page has a true total and true per-status counts, and
  paging reaches every item once, undecided ones first.
- An approval may be undone only by someone who may decide that draft, and only
  while nothing has claimed it. An item never says rejected, or on hold, for a
  draft that went out.
- A missing required field or reason is named.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from robothor.operations.proposer import Proposer
from robothor.operations.store import Conflict, NotPermitted, Operations
from robothor.rooms import dal, review
from robothor.rooms.access import Actor
from robothor.rooms.tests.test_review_lists_pg import GENERIC_SCHEMA

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration

RATED = {"fit_rating": 4, "trust_rating": 5}


@pytest.fixture
def lists(rooms_db, monkeypatch) -> Iterator[SimpleNamespace]:
    from robothor.events import bus
    from robothor.rooms.tests.conftest import committed_connection

    monkeypatch.setattr(review, "get_connection", committed_connection)
    monkeypatch.setattr("robothor.operations.store.get_connection", committed_connection)
    monkeypatch.setattr(bus, "publish", lambda *a, **k: "1-0")
    tenant = rooms_db.tenant
    alice = Actor(user_id=rooms_db.alice, role="admin", tenant_id=tenant)
    bob = Actor(user_id=rooms_db.bob, role="member", tenant_id=tenant)

    def room(**settings: Any) -> str:
        made = dal.create_room(
            tenant,
            kind="review",
            title="Candidates to review",
            agent_id="main",
            created_by=alice.user_id,
            settings={"review_schema": GENERIC_SCHEMA, **settings},
        )
        dal.add_member(tenant, made.id, bob.user_id, assigned=False, added_by=alice.user_id)
        return made.id

    def item(room_id: str, kind: str = "sales.email") -> tuple[review.ReviewItem, str]:
        key = uuid.uuid4().hex
        action = Operations(tenant).propose(
            kind,
            f"review:{key}",
            {"to": ["partner@example.com"], "subject": "Hello", "body": "Hi"},
            proposer=Proposer(run_id=None, room_id=room_id, user_id=alice.user_id),
        )
        made = review.upsert_item(
            tenant, room_id, external_key=key, title="Example", operation_action_id=action
        )
        return made, action

    def status(action: str) -> str:
        rooms_db.cur.execute("SELECT status FROM operation_actions WHERE id = %s", (action,))
        return str(rooms_db.cur.fetchone()[0])

    def set_status(action: str, value: str) -> None:
        rooms_db.cur.execute(
            "UPDATE operation_actions SET status = %s WHERE id = %s", (value, action)
        )

    def decide(who: Actor, it: review.ReviewItem, action_id: str, **kw: Any) -> review.ReviewItem:
        return review.decide_item(
            who,
            it.room_id,
            it.id,
            action_id=action_id,
            expected_rev=it.rev,
            reason="Checked",
            **kw,
        )[0]

    def stored(it: review.ReviewItem) -> tuple[str, int, int]:
        found, decisions = review.get_item(alice, it.room_id, it.id)
        return found.status, found.rev, len(decisions)

    yield SimpleNamespace(
        tenant=tenant,
        other=rooms_db.other,
        alice=alice,
        bob=bob,
        cur=rooms_db.cur,
        room=room,
        item=item,
        status=status,
        set_status=set_status,
        decide=decide,
        stored=stored,
    )
    rooms_db.cur.execute(
        "DELETE FROM crm_people WHERE tenant_id = %s OR tenant_id = %s", (tenant, rooms_db.other)
    )
    rooms_db.cur.execute("DELETE FROM user_accounts WHERE tenant_id = %s", (tenant,))


def test_every_item_of_a_long_list_is_reachable_with_true_totals(lists) -> None:
    room_id = lists.room()
    # 205 decided items outrank 45 pending ones, so a cut by score hides the pending.
    lists.cur.execute(
        "INSERT INTO room_review_items (tenant_id, id, room_id, external_key, item_kind, title, "
        "status, needs_decision, priority_score) "
        "SELECT %s, gen_random_uuid(), %s, 'k-' || n, 'example.candidate', 'Item ' || n, "
        "CASE WHEN n <= 205 THEN 'approved' ELSE 'new' END, n > 205, "
        "CASE WHEN n <= 205 THEN 90 ELSE 10 END FROM generate_series(1, 250) n",
        (lists.tenant, room_id),
    )
    first = review.page_items(lists.bob, room_id)
    assert (first.total, len(first.items)) == (250, 200)
    assert first.counts == {"approved": 205, "new": 45}
    assert all(it.needs_decision for it in first.items[:45])
    second = review.page_items(lists.bob, room_id, offset=200)
    assert (second.total, len(second.items)) == (250, 50)
    assert len({it.id for it in [*first.items, *second.items]}) == 250

    found = review.page_items(lists.bob, room_id, search="Item 24")
    assert found.total == 11  # 24 and 240 to 249
    assert found.counts == {"approved": 1, "new": 10}
    # The Inbox line says the same number the list does.
    assert review.inbox_summaries(lists.bob)[0]["pending_count"] == 45


def test_a_member_may_not_undo_an_approval_they_could_not_make(lists) -> None:
    it, action = lists.item(lists.room())
    approved = lists.decide(lists.alice, it, "approve", field_updates=RATED)
    before = lists.stored(approved)
    with pytest.raises(NotPermitted):
        lists.decide(lists.bob, approved, "reject")
    result = review.bulk_decide_items(
        lists.bob,
        approved.room_id,
        items=[{"item_id": approved.id, "expected_rev": approved.rev}],
        action_id="reject",
        reason="Checked",
    )
    assert result["decided"] == [] and len(result["errors"]) == 1
    assert (lists.stored(approved), lists.status(action)) == (before, "approved")


def test_who_may_decide_a_draft_may_undo_its_approval(lists) -> None:
    it, action = lists.item(lists.room())
    undone = lists.decide(
        lists.alice, lists.decide(lists.alice, it, "approve", field_updates=RATED), "reject"
    )
    assert (undone.status, lists.status(action)) == ("rejected", "cancelled")

    it, action = lists.item(lists.room(member_decidable_action_kinds=["sales.email"]))
    undone = lists.decide(
        lists.bob, lists.decide(lists.alice, it, "approve", field_updates=RATED), "reject"
    )
    assert (undone.status, lists.status(action)) == ("rejected", "cancelled")


@pytest.mark.parametrize("sent", ["executing", "completed", "unknown"])
@pytest.mark.parametrize("answer", ["reject", "hold"])
def test_nothing_is_undone_once_the_draft_was_claimed(lists, answer: str, sent: str) -> None:
    it, action = lists.item(lists.room())
    approved = lists.decide(lists.alice, it, "approve", field_updates=RATED)
    lists.set_status(action, sent)
    before = lists.stored(approved)
    with pytest.raises(review.DraftNotUndoable) as refused:
        lists.decide(lists.alice, approved, answer)
    assert "Nothing was changed" in str(refused.value)
    result = review.bulk_decide_items(
        lists.alice,
        approved.room_id,
        items=[{"item_id": approved.id, "expected_rev": approved.rev}],
        action_id=answer,
        reason="Checked",
    )
    assert result["decided"] == []
    assert result["errors"] == [{"item_id": approved.id, "error": str(refused.value)}]
    assert (lists.stored(approved), lists.status(action)) == (before, sent)


def test_hold_does_not_leave_an_approved_draft_on_its_way_out(lists) -> None:
    it, action = lists.item(lists.room())
    approved = lists.decide(lists.alice, it, "approve", field_updates=RATED)
    with pytest.raises(review.DraftNotUndoable, match="Reject it first"):
        lists.decide(lists.alice, approved, "hold")
    assert (lists.stored(approved)[0], lists.status(action)) == ("approved", "approved")


@pytest.mark.parametrize("over", ["rejected", "cancelled", "failed"])
def test_an_item_whose_draft_never_went_out_can_still_be_closed(lists, over: str) -> None:
    it, action = lists.item(lists.room())
    lists.set_status(action, over)
    assert lists.decide(lists.bob, it, "hold").status == "hold"
    held, _ = review.get_item(lists.bob, it.room_id, it.id)
    assert lists.decide(lists.bob, held, "reject").status == "rejected"
    assert lists.status(action) == over


def test_a_missing_field_or_reason_is_named(lists) -> None:
    it, _ = lists.item(lists.room())
    with pytest.raises(review.ReviewRefused, match="^Fit rating is required.$") as refused:
        lists.decide(lists.alice, it, "approve")
    assert refused.value.field == "fit_rating"
    with pytest.raises(review.ReviewRefused, match="^A reason is required.$") as refused:
        review.decide_item(lists.alice, it.room_id, it.id, action_id="reject", expected_rev=it.rev)
    assert refused.value.field == "reason"
    with pytest.raises(Conflict):
        # An approval still needs a draft that waits.
        Operations(lists.tenant).decide(str(uuid.uuid4()), True, "operator:x")


def _person(lists, tenant: str | None = None) -> str:
    person = str(uuid.uuid4())
    lists.cur.execute(
        "INSERT INTO crm_people (id, tenant_id, first_name, last_name) "
        "VALUES (%s, %s, 'Jane', 'Example')",
        (person, tenant or lists.tenant),
    )
    return person


def _history(lists, person: str) -> list[dict[str, Any]]:
    from robothor.crm.dal import get_person_timeline

    return get_person_timeline(person, contact_only=True, tenant_id=lists.tenant)


def _account(lists, who: Actor, name: str) -> None:
    lists.cur.execute(
        "INSERT INTO user_accounts (id, tenant_id, email, display_name, role) "
        "VALUES (%s, %s, %s, %s, %s)",
        (who.user_id, lists.tenant, f"{name.lower()}@example.com", name, who.role),
    )


@pytest.mark.parametrize("bulk", [False, True])
def test_a_decision_is_in_the_persons_history_without_what_only_the_list_may_show(
    lists, bulk: bool
) -> None:
    _account(lists, lists.bob, "Bob")
    person, room_id = _person(lists), lists.room()
    it = review.upsert_item(
        lists.tenant, room_id, external_key="jane", title="Private title", crm_person_id=person
    )
    if bulk:
        made = review.bulk_decide_items(
            lists.bob,
            room_id,
            items=[{"item_id": it.id, "expected_rev": it.rev}],
            action_id="reject",
            reason="A private reason",
        )
        assert len(made["decided"]) == 1
    else:
        review.decide_item(
            lists.bob,
            room_id,
            it.id,
            action_id="reject",
            expected_rev=it.rev,
            reason="A private reason",
        )
    [row] = _history(lists, person)
    assert (row["source_table"], row["title"]) == ("room_review_decisions", "Rejected by Bob")
    assert row["metadata"] == {"room_id": room_id, "item_id": it.id}
    for private in ("reason", "Private", "Candidates"):
        assert private not in f"{row['title']} {row['snippet']}"


def test_a_refused_decision_and_a_stranger_leave_no_history(lists) -> None:
    person, stranger = _person(lists), _person(lists, lists.other)
    it, action = lists.item(lists.room())
    lists.cur.execute(
        "UPDATE room_review_items SET crm_person_id = %s WHERE id = %s", (person, it.id)
    )
    lists.set_status(action, "completed")
    with pytest.raises(review.DraftNotUndoable):
        lists.decide(lists.alice, it, "reject")
    assert _history(lists, person) == []

    # An id of another company's person: the decision stands, their history does not change.
    it = review.upsert_item(
        lists.tenant, lists.room(), external_key="x", title="X", crm_person_id=stranger
    )
    assert lists.decide(lists.alice, it, "hold").status == "hold"
    lists.cur.execute("SELECT count(*) FROM timeline_activity WHERE person_id = %s", (stranger,))
    assert lists.cur.fetchone()[0] == 0
