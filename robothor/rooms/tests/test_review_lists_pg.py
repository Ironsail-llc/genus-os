"""Real PostgreSQL & RLS integration tests for generic Review List workspaces.

Verifies migration 208_review_lists.sql on live PostgreSQL:
- Forced row-level security (``tenant_isolation``) on ``room_review_items``,
  ``room_review_decisions``, and ``room_review_views`` under ``robothor_app``.
- Cross-tenant isolation: another tenant's review items, decisions, and views
  are invisible and non-writable.
- End-to-end human-only decision lifecycle: create review room -> upsert item
  with AI suggestions and linked ``operation_actions`` row (7-day expiry) ->
  refuse viewer and service actors -> shared non-admin member accepts required
  editable fields and decides -> atomic ``Operations.decide`` approval +
  append-only ``room_review_decisions`` audit row + ``RevisionConflict`` on
  stale ``expected_rev`` -> saved views CRUD -> single-line ``inbox_summaries``.
"""

from __future__ import annotations

import uuid
from typing import Any

import psycopg2
import pytest

from robothor.rooms import dal, review
from robothor.rooms.access import Actor, room_session_key
from robothor.rooms.errors import RevisionConflict, RoomForbidden
from tests.rls_app_role import app_role, rls_tenants  # noqa: F401 - pytest fixtures

pytestmark = pytest.mark.integration

REVIEW_TABLES = ("room_review_items", "room_review_decisions", "room_review_views")

GENERIC_SCHEMA: dict[str, Any] = {
    "item_kind": "example.candidate",
    "columns": [
        {
            "key": "category",
            "label": "Category",
            "type": "badge",
            "sortable": True,
            "filterable": True,
        },
        {
            "key": "score_label",
            "label": "Band",
            "type": "badge",
            "sortable": True,
            "filterable": True,
        },
    ],
    "statuses": [
        {"id": "new", "label": "Needs review", "needs_decision": True},
        {"id": "approved", "label": "Approved", "needs_decision": False},
        {"id": "hold", "label": "Hold", "needs_decision": True},
        {"id": "rejected", "label": "Rejected", "needs_decision": False},
    ],
    "editable_fields": [
        {"key": "fit_rating", "label": "Fit rating", "type": "number"},
        {"key": "trust_rating", "label": "Trust rating", "type": "number"},
    ],
    "actions": [
        {
            "id": "approve",
            "label": "Approve",
            "style": "primary",
            "next_status": "approved",
            "requires_reason": False,
            "requires_fields": ["fit_rating", "trust_rating"],
            "approves_action": True,
            "cancels_action": False,
        },
        {
            "id": "hold",
            "label": "Hold",
            "style": "secondary",
            "next_status": "hold",
            "requires_reason": False,
            "requires_fields": [],
            "approves_action": False,
            "cancels_action": False,
        },
        {
            "id": "reject",
            "label": "Reject",
            "style": "destructive",
            "next_status": "rejected",
            "requires_reason": True,
            "requires_fields": [],
            "approves_action": False,
            "cancels_action": True,
        },
    ],
}


def _seed_review_room(cur: Any, tenant: str) -> dict[str, str]:
    room_id = str(uuid.uuid4())
    owner_id = str(uuid.uuid4())
    member_id = str(uuid.uuid4())
    viewer_id = str(uuid.uuid4())
    item_id = str(uuid.uuid4())
    view_id = str(uuid.uuid4())
    decision_id = str(uuid.uuid4())

    for uid, email, name, role in (
        (owner_id, "alice@example.com", "Alice", "admin"),
        (member_id, "bob@example.com", "Bob", "member"),
        (viewer_id, "carol@example.com", "Carol", "viewer"),
    ):
        cur.execute(
            "INSERT INTO user_accounts (id, tenant_id, email, display_name, role) "
            "VALUES (%s, %s, %s, %s, %s)",
            (uid, tenant, email, name, role),
        )

    import json

    cur.execute(
        "INSERT INTO rooms (tenant_id, id, kind, title, agent_id, session_key, created_by, settings) "
        "VALUES (%s, %s, 'review', 'Items to review', 'main', %s, %s, %s::jsonb)",
        (
            tenant,
            room_id,
            room_session_key("main", room_id),
            owner_id,
            json.dumps({"review_schema": GENERIC_SCHEMA, "default_action_expiry_seconds": 604800}),
        ),
    )
    cur.execute(
        "INSERT INTO room_members (tenant_id, room_id, user_id, assigned) VALUES (%s, %s, %s, TRUE)",
        (tenant, room_id, owner_id),
    )
    cur.execute(
        "INSERT INTO room_members (tenant_id, room_id, user_id, assigned) VALUES (%s, %s, %s, FALSE)",
        (tenant, room_id, member_id),
    )
    cur.execute(
        "INSERT INTO room_members (tenant_id, room_id, user_id, assigned) VALUES (%s, %s, %s, FALSE)",
        (tenant, room_id, viewer_id),
    )
    cur.execute(
        "INSERT INTO room_review_items (tenant_id, id, room_id, external_key, item_kind, title, status, needs_decision) "
        "VALUES (%s, %s, %s, 'ext-seed-1', 'example.candidate', 'Seed Item', 'new', TRUE)",
        (tenant, item_id, room_id),
    )
    cur.execute(
        "INSERT INTO room_review_decisions (tenant_id, id, room_id, item_id, item_rev, action_id, from_status, to_status, decided_by, reason) "
        "VALUES (%s, %s, %s, %s, 1, 'hold', 'new', 'hold', %s, 'initial check')",
        (tenant, decision_id, room_id, item_id, member_id),
    )
    cur.execute(
        "INSERT INTO room_review_views (tenant_id, id, room_id, name, created_by) "
        "VALUES (%s, %s, %s, 'Seed View', %s)",
        (tenant, view_id, room_id, member_id),
    )
    return {
        "room": room_id,
        "owner": owner_id,
        "member": member_id,
        "viewer": viewer_id,
        "item": item_id,
        "view": view_id,
    }


@pytest.mark.parametrize("table", REVIEW_TABLES)
def test_review_list_tables_force_tenant_rls_policy(db_conn, table: str) -> None:
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
            (table,),
        )
        assert cur.fetchone() == (True, True)
        cur.execute(
            "SELECT COUNT(*) FROM pg_policies WHERE tablename = %s AND policyname = 'tenant_isolation'",
            (table,),
        )
        assert cur.fetchone()[0] == 1


def test_cross_tenant_rls_isolates_review_tables_under_app_role(
    db_conn,
    app_role,  # noqa: F811
    rls_tenants,  # noqa: F811
) -> None:
    from robothor.constants import DEFAULT_TENANT
    from robothor.db.connection import get_connection

    other = rls_tenants["a"]
    with db_conn.cursor() as cur:
        theirs = _seed_review_room(cur, other)
        ours = _seed_review_room(cur, DEFAULT_TENANT)

    with get_connection() as conn, conn.cursor() as cur:
        for table in REVIEW_TABLES:
            cur.execute(f"SELECT DISTINCT tenant_id FROM {table}")  # noqa: S608
            seen = {r[0] for r in cur.fetchall()}
            assert other not in seen, f"{table} leaked tenant {other}"
            assert DEFAULT_TENANT in seen, f"{table} hid own tenant"

    # Own tenant read succeeds cleanly BEFORE triggering the expected RLS SQL abort
    bob_ours = Actor(user_id=ours["member"], role="member", tenant_id=DEFAULT_TENANT)
    items = review.list_items(bob_ours, ours["room"])
    assert len(items) == 1

    # Cross-tenant upsert refused because RLS hides the other tenant's room, AND direct SQL insert fails RLS!
    from robothor.rooms.errors import RoomNotFound

    with pytest.raises(RoomNotFound):
        review.upsert_item(
            other,
            theirs["room"],
            external_key="planted",
            title="Planted",
            status="new",
        )
    with pytest.raises(psycopg2.Error), get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO room_review_items (tenant_id, id, room_id, external_key, item_kind, title) "
            "VALUES (%s, %s, %s, 'planted', 'example.candidate', 'Planted')",
            (other, str(uuid.uuid4()), theirs["room"]),
        )


def test_review_lifecycle_atomic_operation_approval_views_and_inbox_rollup(
    rooms_db, monkeypatch
) -> None:
    from robothor.events import bus
    from robothor.operations.store import Operations
    from robothor.rooms.tests.conftest import committed_connection

    monkeypatch.setattr(review, "get_connection", committed_connection)
    monkeypatch.setattr(bus, "publish", lambda *a, **k: "1-0")
    monkeypatch.setattr(
        "robothor.operations.store.get_connection", committed_connection, raising=False
    )

    tenant = rooms_db.tenant
    alice = Actor(user_id=rooms_db.alice, role="admin", tenant_id=tenant)
    bob = Actor(user_id=rooms_db.bob, role="member", tenant_id=tenant)
    carol = Actor(user_id=rooms_db.carol, role="viewer", tenant_id=tenant)
    svc = Actor(user_id="service:agent", role="member", tenant_id=tenant, is_service=True)

    room = dal.create_room(
        tenant,
        kind="review",
        title="Candidates to review",
        agent_id="main",
        created_by=alice.user_id,
        settings={"review_schema": GENERIC_SCHEMA, "default_action_expiry_seconds": 604800},
    )
    dal.add_member(tenant, room.id, bob.user_id, assigned=False, added_by=alice.user_id)
    dal.add_member(tenant, room.id, carol.user_id, assigned=False, added_by=alice.user_id)

    # Propose a 7-day linked operation action
    ops = Operations(tenant)
    action_id = ops.propose(
        "room.email",
        f"review:{room.id}:cand-1",
        {
            "room_id": room.id,
            "to": ["partner@example.com"],
            "subject": "Hello",
            "body": "Checking in",
        },
        expires_seconds=604800,
    )

    # Upsert review item with AI suggestions separate from human-confirmed fields
    saved = review.upsert_item(
        tenant,
        room.id,
        external_key="cand-1",
        title="Dr. Jane Example",
        subtitle="Example · @drjane",
        status="new",
        priority_score=84.5,
        fields={"category": "alpha", "score_label": "priority"},
        suggested_fields={"fit_rating": 80, "trust_rating": 95},
        sections=[
            {"kind": "metrics", "title": "Metrics", "items": [{"label": "Score", "value": "84.5"}]},
            {
                "kind": "evidence_links",
                "title": "Posts",
                "links": [{"label": "Post #1", "url": "https://example.com/post/1"}],
            },
        ],
        operation_action_id=action_id,
    )
    assert saved.rev == 1
    assert saved.needs_decision is True
    assert saved.suggested_fields == {"fit_rating": 80, "trust_rating": 95}
    assert "fit_rating" not in saved.fields

    # Inbox rollup shows exactly 1 summary row with pending_count == 1
    summaries = review.inbox_summaries(bob)
    assert len(summaries) == 1
    assert summaries[0]["room_id"] == room.id
    assert summaries[0]["pending_count"] == 1

    # Viewer and service actors cannot decide
    from robothor.rooms.errors import RoomNotFound

    with pytest.raises(RoomForbidden):
        review.decide_item(carol, room.id, saved.id, action_id="hold", expected_rev=1)
    with pytest.raises((RoomForbidden, RoomNotFound)):
        review.decide_item(svc, room.id, saved.id, action_id="hold", expected_rev=1)

    # Approve without required human fields is refused
    with pytest.raises(ValueError, match="required field"):
        review.decide_item(bob, room.id, saved.id, action_id="approve", expected_rev=1)

    # Shared non-admin member confirms ratings and approves -> atomically approves linked operation_action
    updated, decision = review.decide_item(
        bob,
        room.id,
        saved.id,
        action_id="approve",
        expected_rev=1,
        reason="Strong fit",
        field_updates={"fit_rating": 80, "trust_rating": 95},
    )
    assert updated.status == "approved"
    assert updated.needs_decision is False
    assert updated.rev == 2
    assert updated.fields["fit_rating"] == 80
    assert decision["action_id"] == "approve"
    assert str(decision["decided_by"]) == bob.user_id

    # Linked operation_action is now approved in Postgres
    rooms_db.cur.execute("SELECT status FROM operation_actions WHERE id = %s", (action_id,))
    assert rooms_db.cur.fetchone()[0] == "approved"

    # Stale rev is rejected with RevisionConflict
    with pytest.raises(RevisionConflict):
        review.decide_item(bob, room.id, saved.id, action_id="hold", expected_rev=1)

    # Inbox rollup clears once no pending items remain
    assert review.inbox_summaries(bob) == []

    # Saved views CRUD works for member (personal) and admin (shared)
    v1 = review.create_view(
        bob,
        room.id,
        name="Priority queue",
        filters=[{"field": "priority_score", "op": "gte", "value": 80}],
        sort=[{"field": "priority_score", "dir": "desc"}],
    )
    assert v1.name == "Priority queue"
    assert len(review.list_views(bob, room.id)) == 1
    v1_upd = review.update_view(bob, room.id, v1.id, name="Top queue")
    assert v1_upd.name == "Top queue"
    review.delete_view(bob, room.id, v1.id)
    assert review.list_views(bob, room.id) == []


def test_bulk_decide_items_and_sales_workspace_adapter_on_postgres(rooms_db, monkeypatch) -> None:
    from robothor.events import bus
    from robothor.rooms.tests.conftest import committed_connection
    from robothor.sales import review_workspace as sales_rw

    monkeypatch.setattr(review, "get_connection", committed_connection)
    monkeypatch.setattr(bus, "publish", lambda *a, **k: "1-0")

    tenant = rooms_db.tenant
    alice = Actor(user_id=rooms_db.alice, role="admin", tenant_id=tenant)
    bob = Actor(user_id=rooms_db.bob, role="member", tenant_id=tenant)
    carol = Actor(user_id=rooms_db.carol, role="viewer", tenant_id=tenant)
    svc = Actor(user_id="service:agent", role="member", tenant_id=tenant, is_service=True)

    sales_room = dal.create_room(
        tenant,
        kind="review",
        title="Sales prospects",
        agent_id="main",
        created_by=alice.user_id,
        settings={"review_schema": sales_rw.build_sales_review_schema()},
    )
    dal.add_member(tenant, sales_room.id, bob.user_id, assigned=False, added_by=alice.user_id)
    dal.add_member(tenant, sales_room.id, carol.user_id, assigned=False, added_by=alice.user_id)

    p1 = sales_rw.project_prospect_to_review_room(
        tenant,
        sales_room.id,
        {
            "id": "p-1",
            "name": "Acme Bio",
            "domain": "acme.example",
            "industry": "Biotech",
            "fit_score": 88,
        },
        contacts=[{"name": "Jane Doe", "email": "jane@acme.example"}],
    )
    p2 = sales_rw.project_prospect_to_review_room(
        tenant,
        sales_room.id,
        {
            "id": "p-2",
            "name": "Beta Health",
            "domain": "beta.example",
            "industry": "Wellness",
            "fit_score": 76,
        },
        contacts=[{"name": "Sam Lee", "email": "sam@beta.example"}],
    )

    with pytest.raises(RoomForbidden):
        review.bulk_decide_items(
            carol,
            sales_room.id,
            items=[{"item_id": p1.id, "expected_rev": p1.rev}],
            action_id="hold",
        )
    with pytest.raises(RoomForbidden):
        review.bulk_decide_items(
            svc, sales_room.id, items=[{"item_id": p1.id, "expected_rev": p1.rev}], action_id="hold"
        )

    res = review.bulk_decide_items(
        bob,
        sales_room.id,
        items=[
            {"item_id": p1.id, "expected_rev": p1.rev},
            {"item_id": p2.id, "expected_rev": 999},
        ],
        action_id="hold",
        reason="Batch hold",
    )
    assert len(res["decided"]) == 1
    assert res["decided"][0]["item"].id == p1.id
    assert res["decided"][0]["item"].status == "hold"
    assert len(res["conflicts"]) == 1
    assert res["conflicts"][0]["item_id"] == p2.id
    assert res["errors"] == []
