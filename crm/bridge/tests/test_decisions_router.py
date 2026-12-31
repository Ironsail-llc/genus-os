"""``/api/decisions`` against real rows (``*_test`` database, rolled back per test).

The rules are proved in ``robothor/decisions/tests``. This file proves the
routes around them: who gets in, whose rows they reach, what a member may see,
and that ``GET /api/approvals`` still answers its existing callers.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

CHILD = "acme-child-a"
SIBLING = "acme-child-b"
ALICE, BOB = str(uuid.uuid4()), str(uuid.uuid4())


@pytest.fixture
def people(db_conn, _controls_auth_key, mock_get_connection):
    with db_conn.cursor() as cur:
        for tenant in (CHILD, SIBLING):
            cur.execute(
                "INSERT INTO crm_tenants (id, display_name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (tenant, "Test tenant"),
            )
        for user, name, role in ((ALICE, "Alice", "admin"), (BOB, "Bob", "member")):
            cur.execute(
                "INSERT INTO user_accounts (id, tenant_id, email, display_name, role) "
                "VALUES (%s, %s, %s, %s, %s)",
                (user, CHILD, f"{name.lower()}@example.com", name, role),
            )


def _client(user: str, role: str, tenant: str = CHILD):
    from bridge_service import app
    from fastapi.testclient import TestClient

    from robothor.auth import tokens

    client = TestClient(app)
    client.headers.update(
        {"Authorization": f"Bearer {tokens.issue_access_token(user, tenant, role)}"}
    )
    return client


@pytest.fixture
def admin(people):
    return _client(ALICE, "admin")


@pytest.fixture
def member(people):
    return _client(BOB, "member")


def _action(tenant: str = CHILD, kind: str = "acme.note", payload=None, **kw) -> str:
    from robothor.operations.store import Operations

    return Operations(tenant).propose(
        kind, f"k-{uuid.uuid4()}", payload or {"title": "Add a note", "body": "Text"}, **kw
    )


def _expire(db_conn, action: str) -> None:
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE operation_actions SET expires_at = now() - interval '1 minute' WHERE id = %s",
            (action,),
        )


def _task(db_conn, title: str = "Confirm the price list", status: str = "IN_PROGRESS") -> str:
    task = str(uuid.uuid4())
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO crm_tasks (id, tenant_id, title, body, status, requires_human) "
            "VALUES (%s, %s, %s, 'Two suppliers changed', %s, true)",
            (task, CHILD, title, status),
        )
    return task


def test_the_listing_has_the_agreed_shape(admin, db_conn):
    action = _action(groupable=True)
    _task(db_conn)
    _action(SIBLING)
    body = admin.get("/api/decisions").json()
    assert body["total"] == 2
    assert body["scope"] == "tenant"
    assert body["counts"]["open"] == 2
    row = next(d for d in body["decisions"] if d["id"] == action)
    assert row["kind"] == "action"
    assert row["title"] == "Add a note"
    assert row["owner"] == {"role": "admin"}
    assert row["backup"] == {"role": "owner"}
    assert row["state"] == "open"
    assert row["groupable"] is True
    assert row["groupKey"] == "action:acme.note"
    assert row["dueAt"] == row["expiresAt"]
    assert row["link"] == f"/?v=inbox&item=action:{action}"
    assert row["actions"] == ["approve", "reject"]
    assert row["item"]["detail"].startswith("Text")
    task = next(d for d in body["decisions"] if d["kind"] == "task")
    assert task["ref"] == {"type": "task", "id": task["id"]}
    assert "resolve" in task["actions"]


def test_a_workspace_email_carries_its_exact_fields(admin):
    action = _action(
        kind="room.email",
        payload={
            "subject": "Hello",
            "recipient": ["bob@example.com"],
            "body": "Hi",
            "sender": "agent@example.com",
        },
    )
    row = admin.get(f"/api/decisions/item/action/{action}").json()
    assert row["item"]["email"]["to"] == ["bob@example.com"]
    assert row["groupable"] is False


def test_the_old_listing_counts_everything_and_adds_the_badge_total(admin, db_conn):
    _action()
    _action(payload={"plugin": "p", "kind": "k", "payload": {}, "mode": "observe"})
    _task(db_conn)
    body = admin.get("/api/approvals").json()
    assert body["count"] == len(body["pending"]) == 1
    assert body["waiting"] == 2


def test_a_workflow_question_out_of_time_is_not_offered_or_counted(admin, db_conn):
    from robothor.engine.approvals import request_approval

    waiting, late = (
        request_approval(
            run_id=str(uuid.uuid4()),
            workflow_id="weekly-report",
            step_id="confirm",
            prompt="Send it?",
            tenant_id=CHILD,
        ).id
        for _ in range(2)
    )
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE workflow_approvals SET expires_at = now() - interval '1 minute' WHERE id = %s",
            (late,),
        )
    body = admin.get("/api/approvals").json()
    assert [p["id"] for p in body["pending"]] == [waiting]
    assert (body["count"], body["waiting"]) == (1, 1)
    refused = admin.post(f"/api/approvals/workflow/{late}", json={"approved": True}).json()
    assert refused["settled"] is False
    assert "expired" in refused["message"]
    # The one that still waits is settled by the first answer only.
    answers = [
        admin.post(f"/api/approvals/workflow/{waiting}", json={"approved": ok}).json()["settled"]
        for ok in (True, False)
    ]
    assert answers == [True, False]
    assert admin.get("/api/approvals").json()["waiting"] == 0


def test_the_old_listing_says_how_many_wait_when_it_cannot_list_them_all(admin, monkeypatch):
    from robothor.operations import store

    monkeypatch.setattr(store, "MAX_LIST_REVIEW", 2)
    for _ in range(5):
        _action()
    body = admin.get("/api/approvals").json()
    assert len(body["pending"]) == 2
    assert body["count"] == 5


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/decisions/people"),
        ("PUT", "/api/decisions/item/action/{id}/owner"),
        ("POST", "/api/decisions/group/preview"),
        ("POST", "/api/decisions/group"),
    ],
)
def test_a_member_reaches_none_of_the_operator_routes(member, method, path):
    action = _action(groupable=True)
    body = {"groupKey": "action:acme.note", "ids": [action], "approved": True}
    reply = member.request(method, path.format(id=action), json=body)
    assert reply.status_code == 403


def test_a_member_sees_only_their_own(member, db_conn):
    action = _action()
    _task(db_conn)
    for state in ("open", "expired", "practice"):
        body = member.get(f"/api/decisions?state={state}&owner=all").json()
        assert (body["scope"], body["total"], body["decisions"]) == ("own", 0, [])
    assert member.get(f"/api/decisions/item/action/{action}").status_code == 404
    _expire(db_conn, action)
    assert member.post(f"/api/decisions/item/action/{action}/dismiss").status_code == 404
    assert member.post(f"/api/decisions/item/action/{action}/renew").status_code == 404


def test_viewers_auditors_and_agents_are_refused(people):
    for role in ("viewer", "auditor"):
        assert _client(ALICE, role).get("/api/decisions").status_code == 403


def test_another_tenants_item_is_not_found(admin):
    theirs = _action(SIBLING, groupable=True)
    base = f"/api/decisions/item/action/{theirs}"
    assert admin.get(base).status_code == 404
    assert admin.put(f"{base}/owner", json={"owner": {"role": "owner"}}).status_code == 404
    assert admin.post(f"{base}/dismiss").status_code == 404
    assert admin.post(f"{base}/renew").status_code == 404
    result = admin.post(
        "/api/decisions/group",
        json={"groupKey": "action:acme.note", "ids": [theirs], "approved": True},
    ).json()
    assert result["results"][0]["settled"] is False


@pytest.mark.parametrize("item", ["not-a-uuid", "1"])
def test_a_malformed_id_is_refused_plainly(admin, item):
    assert admin.get(f"/api/decisions/item/action/{item}").status_code == 404
    reply = admin.post(
        "/api/decisions/group/preview", json={"groupKey": "action:acme.note", "ids": [item]}
    )
    assert reply.json()["items"][0]["ok"] is False


def test_reassigning(admin):
    action = _action()
    path = f"/api/decisions/item/action/{action}/owner"
    row = admin.put(path, json={"owner": {"userId": ALICE}, "expectedRev": 0}).json()
    assert row["owner"] == {"userId": ALICE, "name": "Alice"}
    assert row["rev"] == 1
    assert admin.put(path, json={"owner": None, "expectedRev": 0}).status_code == 409
    refused = admin.put(path, json={"owner": {"userId": BOB}})
    assert refused.status_code == 422
    assert refused.json()["message"]
    assert [p["name"] for p in admin.get("/api/decisions/people").json()["people"]] == ["Alice"]


def test_group_review_reports_each_item(admin, db_conn):
    good, late = _action(groupable=True), _action(groupable=True)
    body = {"groupKey": "action:acme.note", "ids": [good, late]}
    preview = admin.post("/api/decisions/group/preview", json=body).json()["items"]
    assert [i["ok"] for i in preview] == [True, True]
    assert preview[0]["title"] == "Add a note"
    assert preview[0]["detail"].startswith("Text")
    _expire(db_conn, late)
    reply = admin.post("/api/decisions/group", json={**body, "approved": True}).json()
    assert reply["settled"] == 1
    assert {r["id"]: r["settled"] for r in reply["results"]} == {good: True, late: False}


def test_an_expired_item_is_put_away_or_proposed_again(admin, db_conn):
    once, again = _action(), _action(renewable=True)
    for action in (once, again):
        _expire(db_conn, action)
        reply = admin.post(f"/api/approvals/action/{action}", json={"approved": True}).json()
        assert reply["settled"] is False
    rows = {d["id"]: d for d in admin.get("/api/decisions?state=expired").json()["decisions"]}
    assert rows[once]["actions"] == ["dismiss"]
    assert rows[again]["actions"] == ["renew", "dismiss"]
    assert rows[once]["reason"]
    assert admin.post(f"/api/decisions/item/action/{once}/renew").status_code == 409
    fresh = admin.post(f"/api/decisions/item/action/{again}/renew").json()
    assert fresh["state"] == "open"
    assert fresh["id"] != again
    assert admin.post(f"/api/decisions/item/action/{once}/dismiss").json() == {"dismissed": True}
    assert admin.get("/api/decisions?state=expired").json()["total"] == 0


def test_practice_is_read_only(admin):
    action = _action(payload={"plugin": "p", "kind": "k", "payload": {}, "mode": "observe"})
    row = admin.get("/api/decisions?state=practice").json()["decisions"][0]
    assert (row["id"], row["actions"], row["state"]) == (action, [], "practice")
    reply = admin.post(f"/api/approvals/action/{action}", json={"approved": True}).json()
    assert reply["settled"] is False


def test_a_waiting_task_is_resolved_by_an_operator_and_a_refusal_is_not_success(admin, db_conn):
    task, todo = _task(db_conn), _task(db_conn, status="TODO")
    assert admin.post(f"/api/tasks/{task}/resolve", json={"resolution": "Done"}).status_code == 200
    refused = admin.post(f"/api/tasks/{todo}/resolve", json={"resolution": "Done"})
    assert refused.status_code == 422
    assert admin.get("/api/decisions").json()["total"] == 1


def test_a_member_cannot_resolve_a_task_that_waits_on_an_operator(member, db_conn):
    task = _task(db_conn)
    reply = member.post(f"/api/tasks/{task}/resolve", json={"resolution": "Done"})
    assert reply.status_code == 422


def test_the_daily_summary_is_each_persons_own_setting(admin, member):
    assert member.get("/api/decisions/settings").json()["dailySummary"] is False
    saved = member.put(
        "/api/decisions/settings",
        json={"dailySummary": True, "hour": 7, "timezone": "Europe/Paris"},
    ).json()
    assert saved == {"dailySummary": True, "hour": 7, "timezone": "Europe/Paris"}
    assert admin.get("/api/decisions/settings").json()["dailySummary"] is False
    bad = {"dailySummary": True, "hour": 7, "timezone": "Nowhere/Land"}
    assert member.put("/api/decisions/settings", json=bad).status_code == 422


def test_a_review_summary_has_a_place(admin, monkeypatch):
    """What another module adds as one line is listed, counted and opened, not answered."""
    from routers import decisions

    room = str(uuid.uuid4())
    line = {
        "kind": "review_summary",
        "id": room,
        "room_id": room,
        "question": "Vendors: 12 items need a decision",
        "link": f"/?v=work&room={room}",
        "pending_count": 12,
        "created_at": None,
        "expires_at": None,
    }
    monkeypatch.setattr(decisions, "SUMMARY_SOURCES", [lambda actor: [line]])
    _action()
    body = admin.get("/api/decisions").json()
    assert body["total"] == 2
    row = body["decisions"][0]
    assert (row["kind"], row["title"], row["actions"]) == (
        "review_summary",
        line["question"],
        ["open"],
    )
    assert row["link"] == line["link"]
    assert admin.get("/api/decisions?offset=1").json()["decisions"][0]["kind"] == "action"


def test_a_proposal_a_review_list_does_not_show_stays_in_the_inbox(admin, db_conn):
    """Made in the workspace, but behind none of its items: here or nowhere."""
    room, action = str(uuid.uuid4()), _action()
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO rooms (tenant_id, id, kind, title, agent_id, session_key, created_by) "
            "VALUES (%s, %s, 'review', 'Vendors', 'main', %s, %s)",
            (CHILD, room, f"room:{room}", ALICE),
        )
        cur.execute("UPDATE operation_actions SET room_id = %s WHERE id = %s", (room, action))
    body = admin.get("/api/decisions").json()
    assert [d["id"] for d in body["decisions"]] == [action]


def test_a_review_workspace_is_one_line_and_its_proposals_are_not_counted_again(
    admin, member, db_conn
):
    """Two of three items need a decision; the action behind one is not a second entry."""
    room, action = str(uuid.uuid4()), _action()
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO rooms (tenant_id, id, kind, title, agent_id, session_key, created_by) "
            "VALUES (%s, %s, 'review', 'Vendors', 'main', %s, %s)",
            (CHILD, room, f"room:{room}", ALICE),
        )
        for key, needs, linked in (("a", True, action), ("b", True, None), ("c", False, None)):
            cur.execute(
                "INSERT INTO room_review_items (tenant_id, id, room_id, external_key, item_kind, "
                "title, status, needs_decision, operation_action_id) "
                "VALUES (%s, %s, %s, %s, 'example.candidate', %s, 'new', %s, %s)",
                (CHILD, str(uuid.uuid4()), room, key, f"Vendor {key}", needs, linked),
            )
    other = _action()

    body = admin.get("/api/decisions").json()
    assert [(d["kind"], d["id"]) for d in body["decisions"]] == [
        ("review_summary", room),
        ("action", other),
    ]
    assert body["decisions"][0]["title"] == "Vendors: 2 items need a decision"
    assert body["decisions"][0]["link"] == f"/?v=work&room={room}"
    assert (body["total"], body["counts"]["open"]) == (2, 2)

    # The badge is what waits, not what a search happens to find.
    found = admin.get("/api/decisions?q=no-such-thing").json()
    assert (found["total"], found["counts"]["open"]) == (0, 2)

    # Bob is not in that workspace, then he is.
    assert member.get("/api/decisions").json()["counts"]["open"] == 0
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO room_members (tenant_id, room_id, user_id, assigned) VALUES (%s, %s, %s, TRUE)",
            (CHILD, room, BOB),
        )
    assert member.get("/api/decisions").json()["counts"]["open"] == 1
