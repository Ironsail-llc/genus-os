"""A member with something of their own in the Inbox, over real rows.

``test_decisions_router.py`` proves what a member cannot reach. This file proves
what they can: the email their own turn drafted in a workspace whose task is
theirs. They list it, are reminded of it, put it away once it expired, or propose
it again, and the ledger records them as ``member:<id>``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from robothor.decisions.tests.conftest import db, decisions  # noqa: F401
from robothor.rooms.tests import test_member_approval as own
from robothor.rooms.tests.conftest import rooms_db  # noqa: F401
from robothor.rooms.tests.staff import staff_db  # noqa: F401

pytestmark = pytest.mark.integration

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def email(db):  # noqa: F811
    """An email Alice's own turn drafted, eight hours from its deadline."""
    room = own.task_room(db, caller=db.alice, assignee=db.alice, access="assigned")
    action = own.action_for(db, caller=db.alice, proposer="mine", room=room)
    db.cur.execute(
        "UPDATE operation_actions SET created_at = now() - interval '10 hours', "
        "expires_at = now() + interval '8 hours' WHERE id = %s",
        (action,),
    )
    db.cur.execute("DELETE FROM crm_agent_notifications WHERE tenant_id = %s", (db.tenant,))
    return action


def _expire(db, action):  # noqa: F811
    db.cur.execute(
        "UPDATE operation_actions SET expires_at = now() - interval '1 minute' WHERE id = %s",
        (action,),
    )


@pytest.fixture
def alice(db, _controls_auth_key):  # noqa: F811
    from bridge_service import app
    from fastapi.testclient import TestClient

    from robothor.auth import tokens

    client = TestClient(app)
    token = tokens.issue_access_token(db.alice, db.tenant, "member")
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def _ids(client, state="open"):
    body = client.get(f"/api/decisions?state={state}").json()
    assert body["scope"] == "own"
    assert body["total"] == len(body["decisions"]) == body["counts"][state]
    return [d["id"] for d in body["decisions"]]


def _actors(db, action):  # noqa: F811
    db.cur.execute(
        "SELECT event, actor FROM operation_audit WHERE tenant_id = %s AND entity_id = %s",
        (db.tenant, action),
    )
    return dict(db.cur.fetchall())


def test_they_list_and_open_their_own(db, email, alice):  # noqa: F811
    own_other = own.propose(db, run_id=None, for_user=db.bob, room_id=None)
    assert _ids(alice) == [email]
    row = alice.get(f"/api/decisions/item/action/{email}").json()
    assert row["owner"] == {"userId": db.alice, "name": "Alice"}
    assert row["actions"] == ["approve", "reject"]
    assert alice.get(f"/api/decisions/item/action/{own_other}").status_code == 404


def test_their_expired_list_goes_back_ninety_days(db, email, alice):  # noqa: F811
    for age, listed in (("89 days", [email]), ("91 days", [])):
        db.cur.execute(
            "UPDATE operation_actions SET created_at = now() - interval '100 days', "
            "expires_at = now() - %s::interval WHERE id = %s",
            (age, email),
        )
        assert _ids(alice, "expired") == listed
    # A link still opens it, and it can still be put away.
    assert alice.get(f"/api/decisions/item/action/{email}").status_code == 200
    assert alice.post(f"/api/decisions/item/action/{email}/dismiss").json() == {"dismissed": True}


def test_they_put_their_expired_one_away(db, email, alice):  # noqa: F811
    _expire(db, email)
    assert _ids(alice) == []
    assert _ids(alice, "expired") == [email]
    assert alice.post(f"/api/decisions/item/action/{email}/dismiss").json() == {"dismissed": True}
    assert _ids(alice, "expired") == []
    assert _actors(db, email)["decision.dismissed"] == f"member:{db.alice}"


def test_they_propose_it_again_and_it_is_theirs_to_decide(db, email, alice):  # noqa: F811
    _expire(db, email)
    fresh = alice.post(f"/api/decisions/item/action/{email}/renew").json()
    assert (fresh["state"], fresh["owner"]["userId"]) == ("open", db.alice)
    assert _ids(alice) == [fresh["id"]]
    assert _ids(alice, "expired") == []
    assert _actors(db, email)["action.renewed"] == f"member:{db.alice}"
    answer = alice.post(f"/api/approvals/action/{fresh['id']}", json={"approved": False}).json()
    assert answer["settled"] is True


def _notes(db, user):  # noqa: F811
    db.cur.execute(
        "SELECT metadata->>'event', metadata->>'link' FROM crm_agent_notifications "
        "WHERE tenant_id = %s AND to_agent = %s ORDER BY created_at",
        (db.tenant, user),
    )
    return db.cur.fetchall()


def test_they_are_reminded_while_it_is_still_theirs(db, email):  # noqa: F811
    from robothor.decisions.reminders import sweep

    sweep(db.tenant)
    assert _notes(db, db.alice) == [("decision_reminder", f"/?v=inbox&item=action:{email}")]
    assert _notes(db, db.dana) == []


def test_once_it_is_not_theirs_the_administrators_are_reminded(db, email):  # noqa: F811
    from robothor.decisions.reminders import sweep

    db.cur.execute(
        "UPDATE crm_tasks SET assignee_id = %s WHERE tenant_id = %s", (db.bob, db.tenant)
    )
    sweep(db.tenant)
    assert _notes(db, db.alice) == []
    assert len(_notes(db, db.dana)) == 1


def test_their_daily_summary_counts_only_their_own(db, email, decisions):  # noqa: F811
    from robothor.decisions.reminders import sweep

    own.propose(db, run_id=None, for_user=db.bob, room_id=None)
    decisions.save_settings(db.alice, daily_summary=True, summary_hour=0, timezone="UTC")
    sweep(db.tenant)
    db.cur.execute(
        "SELECT subject FROM crm_agent_notifications WHERE to_agent = %s "
        "AND metadata->>'event' = 'decision_summary'",
        (db.alice,),
    )
    assert db.cur.fetchall() == [("Today in your Inbox: 1 waiting on you",)]
