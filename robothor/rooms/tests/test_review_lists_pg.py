"""Real PostgreSQL & RLS integration tests for generic Review List workspaces.

Verifies migration 209_review_lists.sql on live PostgreSQL:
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

REVIEW_TABLES = (
    "room_review_items",
    "room_review_decisions",
    "room_review_views",
    "room_review_suggested_views",
)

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
    cur.execute(
        "INSERT INTO room_review_suggested_views (tenant_id, room_id, user_id, label) "
        "VALUES (%s, %s, %s, 'Seed Suggested')",
        (tenant, room_id, member_id),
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

    # Propose a 7-day room-bound operation action plus an unrelated regular action
    from robothor.operations.proposer import Proposer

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
        proposer=Proposer(run_id=None, room_id=room.id, user_id=alice.user_id),
    )
    unrelated_action_id = ops.propose(
        "sales.email",
        f"regular:{room.id}:unrelated-1",
        {"to": ["other@example.com"], "subject": "Regular", "body": "Keep in flat Inbox"},
        expires_seconds=86400,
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

    # Real-PG Inbox _pending excludes the review-linked action while keeping unrelated actions + 1 rollup line
    import sys
    from pathlib import Path

    bridge_dir = str(Path(__file__).resolve().parents[3] / "crm" / "bridge")
    if bridge_dir not in sys.path:
        sys.path.insert(0, bridge_dir)
    from routers import approvals as approvals_router

    monkeypatch.setattr(approvals_router, "list_pending_approvals", lambda **kw: [])
    monkeypatch.setattr(approvals_router, "list_pending_questions", lambda **kw: [])
    pending_items = approvals_router._pending(tenant, actor=alice)
    action_ids_in_inbox = {p["id"] for p in pending_items if p["kind"] == "action"}
    assert action_id not in action_ids_in_inbox
    assert unrelated_action_id in action_ids_in_inbox
    assert any(p["kind"] == "review_summary" and p["room_id"] == room.id for p in pending_items)

    # Viewer and service actors cannot decide
    from robothor.rooms.errors import RoomNotFound

    with pytest.raises(RoomForbidden):
        review.decide_item(carol, room.id, saved.id, action_id="hold", expected_rev=1)
    with pytest.raises((RoomForbidden, RoomNotFound)):
        review.decide_item(svc, room.id, saved.id, action_id="hold", expected_rev=1)

    # Approve without required human fields is refused
    with pytest.raises(ValueError, match="Fit rating is required"):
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

    # Agent refresh after human decision preserves approved status and does not re-open Inbox
    refreshed = review.upsert_item(
        tenant,
        room.id,
        external_key="cand-1",
        title="Dr. Jane Example (refreshed)",
        status="new",
        priority_score=88.0,
        fields={"category": "alpha", "score_label": "priority"},
        operation_action_id=action_id,
    )
    assert refreshed.status == "approved"
    assert refreshed.needs_decision is False
    assert refreshed.decided_by == bob.user_id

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


def test_review_privilege_escalation_blocked_and_atomic_decision_rollback_on_postgres(
    rooms_db, monkeypatch
) -> None:
    from robothor.events import bus
    from robothor.operations.proposer import Proposer
    from robothor.operations.store import NotPermitted, Operations
    from robothor.rooms.tests.conftest import committed_connection

    published: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(review, "get_connection", committed_connection)
    monkeypatch.setattr(
        bus,
        "publish",
        lambda stream, etype, payload, **k: published.append((stream, etype, payload)) or "1-0",
    )
    monkeypatch.setattr(
        "robothor.operations.store.get_connection", committed_connection, raising=False
    )

    tenant = rooms_db.tenant
    alice = Actor(user_id=rooms_db.alice, role="admin", tenant_id=tenant)
    bob = Actor(user_id=rooms_db.bob, role="member", tenant_id=tenant)

    room_a = dal.create_room(
        tenant,
        kind="review",
        title="Workspace A",
        agent_id="main",
        created_by=alice.user_id,
        settings={"review_schema": GENERIC_SCHEMA},
    )
    room_b = dal.create_room(
        tenant,
        kind="review",
        title="Workspace B",
        agent_id="main",
        created_by=alice.user_id,
        settings={"review_schema": GENERIC_SCHEMA},
    )
    dal.add_member(tenant, room_a.id, bob.user_id, assigned=False, added_by=alice.user_id)

    ops = Operations(tenant)
    unscoped_action = ops.propose(
        "admin.billing",
        f"unscoped:{uuid.uuid4()}",
        {"amount": 5000},
        expires_seconds=86400,
    )
    foreign_room_action = ops.propose(
        "room.email",
        f"foreign:{uuid.uuid4()}",
        {"room_id": room_b.id, "subject": "Other room"},
        expires_seconds=86400,
        proposer=Proposer(run_id=None, room_id=room_b.id, user_id=alice.user_id),
    )
    valid_action = ops.propose(
        "room.email",
        f"valid:{uuid.uuid4()}",
        {"room_id": room_a.id, "subject": "Room A"},
        expires_seconds=86400,
        proposer=Proposer(run_id=None, room_id=room_a.id, user_id=alice.user_id),
    )

    # 1. upsert_item refuses linking an unscoped or foreign-room action.
    with pytest.raises(ValueError, match="belong to this review workspace"):
        review.upsert_item(
            tenant,
            room_a.id,
            external_key="esc-1",
            title="Escalation Attempt 1",
            operation_action_id=unscoped_action,
        )
    with pytest.raises(ValueError, match="belong to this review workspace"):
        review.upsert_item(
            tenant,
            room_a.id,
            external_key="esc-2",
            title="Escalation Attempt 2",
            operation_action_id=foreign_room_action,
        )

    # 2. Even if an unscoped action is forced into DB directly, decide_item refuses it
    #    AND atomically rolls back item + decision rows with zero published events.
    item = review.upsert_item(
        tenant,
        room_a.id,
        external_key="esc-3",
        title="Forced Link Item",
        operation_action_id=valid_action,
    )
    published.clear()

    # Stale expected_rev fails under FOR UPDATE BEFORE touching operation_actions or publishing.
    with pytest.raises(RevisionConflict):
        review.decide_item(
            bob,
            room_a.id,
            item.id,
            action_id="approve",
            expected_rev=99,
            field_updates={"fit_rating": 80, "trust_rating": 95},
        )
    rooms_db.cur.execute("SELECT status FROM operation_actions WHERE id = %s", (valid_action,))
    assert rooms_db.cur.fetchone()[0] == "review"
    assert not any(ev[1] == "operation_action.approved" for ev in published)

    # Force unscoped_action onto the item row to test defense-in-depth under the lock.
    rooms_db.cur.execute(
        "UPDATE room_review_items SET operation_action_id = %s WHERE id = %s",
        (unscoped_action, item.id),
    )
    rooms_db.cur.connection.commit()
    with pytest.raises(NotPermitted):
        review.decide_item(
            bob,
            room_a.id,
            item.id,
            action_id="approve",
            expected_rev=1,
            field_updates={"fit_rating": 80, "trust_rating": 95},
        )
    # Single-transaction rollback: item rev stayed 1, status stayed 'new', 0 decision rows, action still 'review'!
    rooms_db.cur.execute("SELECT status, rev FROM room_review_items WHERE id = %s", (item.id,))
    assert rooms_db.cur.fetchone() == ("new", 1)
    rooms_db.cur.execute(
        "SELECT COUNT(*) FROM room_review_decisions WHERE item_id = %s", (item.id,)
    )
    assert rooms_db.cur.fetchone()[0] == 0
    rooms_db.cur.execute("SELECT status FROM operation_actions WHERE id = %s", (unscoped_action,))
    assert rooms_db.cur.fetchone()[0] == "review"
    assert published == []

    # 3. Non-admin member Reject transitions a room-bound 'review' action (with proposed_by=None)
    #    to 'rejected' in the SAME transaction — never leaving the draft live and approvable!
    reject_action = ops.propose(
        "room.email",
        f"reject:{uuid.uuid4()}",
        {"room_id": room_a.id, "subject": "Reject me", "body": "Exact body"},
        expires_seconds=86400,
        proposer=Proposer(run_id=None, room_id=room_a.id, user_id=alice.user_id),
    )
    reject_item = review.upsert_item(
        tenant,
        room_a.id,
        external_key="reject-me-1",
        title="Reject Candidate",
        operation_action_id=reject_action,
    )
    # get_linked_action returns real non-truncated payload for room_a and None for foreign room_b.
    linked = review.get_linked_action(tenant, room_a.id, reject_action)
    assert linked is not None and linked["payload"]["body"] == "Exact body"
    assert review.get_linked_action(tenant, room_b.id, reject_action) is None

    rejected_item, reject_dec = review.decide_item(
        bob,
        room_a.id,
        reject_item.id,
        action_id="reject",
        expected_rev=1,
        reason="Not a campaign fit",
    )
    assert rejected_item.status == "rejected"
    assert reject_dec["action_id"] == "reject"
    rooms_db.cur.execute("SELECT status FROM operation_actions WHERE id = %s", (reject_action,))
    assert rooms_db.cur.fetchone()[0] == "rejected"

    # 4. Suggested views are stored server-side per user (never leak to other room members).
    saved_sv = review.save_suggested_view(
        bob,
        room_a.id,
        filters=[{"field": "category", "op": "eq", "value": "alpha"}],
        sort=[{"field": "priority_score", "dir": "desc"}],
        search="alpha",
        label="Bob filter",
    )
    assert saved_sv["label"] == "Bob filter"
    assert review.get_suggested_view(bob, room_a.id)["search"] == "alpha"
    assert review.get_suggested_view(alice, room_a.id) is None
    review.clear_suggested_view(bob, room_a.id)
    assert review.get_suggested_view(bob, room_a.id) is None

    # 5. Member cannot approve operator-only action kinds (like sales.email) even when room-bound!
    sales_action = ops.propose(
        "sales.email",
        f"sales-esc:{uuid.uuid4()}",
        {"room_id": room_a.id, "subject": "Sales outreach", "body": "Operator only"},
        proposer=Proposer(run_id=None, room_id=room_a.id, user_id=alice.user_id),
    )
    # Operations.propose without expires_seconds automatically applied the review room's 48h default!
    rooms_db.cur.execute(
        "SELECT EXTRACT(EPOCH FROM (expires_at - created_at)) FROM operation_actions WHERE id = %s",
        (sales_action,),
    )
    ttl_seconds = float(rooms_db.cur.fetchone()[0])
    assert 172000 <= ttl_seconds <= 173500

    sales_item = review.upsert_item(
        tenant,
        room_a.id,
        external_key="sales-esc-1",
        title="Sales Draft Item",
        operation_action_id=sales_action,
    )
    with pytest.raises(NotPermitted):
        review.decide_item(
            bob,
            room_a.id,
            sales_item.id,
            action_id="approve",
            expected_rev=1,
            field_updates={"fit_rating": 80, "trust_rating": 95},
        )
    # Operator Alice CAN approve it, and a subsequent refresh with operation_action_id=None
    # does NOT cancel or detach the already-approved action!
    review.decide_item(
        alice,
        room_a.id,
        sales_item.id,
        action_id="approve",
        expected_rev=1,
        field_updates={"fit_rating": 80, "trust_rating": 95},
    )
    refreshed_decided = review.upsert_item(
        tenant,
        room_a.id,
        external_key="sales-esc-1",
        title="Sales Draft Item (refreshed)",
        operation_action_id=None,
    )
    assert refreshed_decided.operation_action_id == sales_action
    rooms_db.cur.execute("SELECT status FROM operation_actions WHERE id = %s", (sales_action,))
    assert rooms_db.cur.fetchone()[0] == "approved"

    # 6. Rejecting an item whose linked draft has already expired MUST succeed (no 409 trap!).
    expired_action = ops.propose(
        "room.email",
        f"expired:{uuid.uuid4()}",
        {"room_id": room_a.id, "subject": "Expired draft", "body": "Too old"},
        expires_seconds=600,
        proposer=Proposer(run_id=None, room_id=room_a.id, user_id=alice.user_id),
    )
    expired_item = review.upsert_item(
        tenant,
        room_a.id,
        external_key="expired-reject-1",
        title="Expired Draft Candidate",
        operation_action_id=expired_action,
    )
    rooms_db.cur.execute(
        "UPDATE operation_actions SET expires_at = now() - interval '1 hour' WHERE id = %s",
        (expired_action,),
    )
    rooms_db.cur.connection.commit()

    exp_rejected, exp_dec = review.decide_item(
        bob,
        room_a.id,
        expired_item.id,
        action_id="reject",
        expected_rev=1,
        reason="Draft timed out over weekend",
    )
    assert exp_rejected.status == "rejected"
    assert exp_rejected.needs_decision is False
    assert exp_dec["action_id"] == "reject"
    rooms_db.cur.execute("SELECT status FROM operation_actions WHERE id = %s", (expired_action,))
    assert rooms_db.cur.fetchone()[0] == "cancelled"

    # 7. Unlinked pending draft proposed inside a review room STILL appears in Inbox _pending
    #    (never orphaned unseen!), and a pending draft on a decided item also stays visible.
    import sys
    from pathlib import Path

    bridge_dir = str(Path(__file__).resolve().parents[3] / "crm" / "bridge")
    if bridge_dir not in sys.path:
        sys.path.insert(0, bridge_dir)
    from routers import approvals as approvals_router

    monkeypatch.setattr(approvals_router, "list_pending_approvals", lambda **kw: [])
    monkeypatch.setattr(approvals_router, "list_pending_questions", lambda **kw: [])

    unlinked_room_action = ops.propose(
        "sales.email",
        f"unlinked-room:{uuid.uuid4()}",
        {
            "room_id": room_a.id,
            "recipient": "lead@example.com",
            "subject": "Orphaned",
            "body": "Hi",
        },
        proposer=Proposer(run_id=None, room_id=room_a.id, user_id=alice.user_id),
    )
    decided_item_pending_action = ops.propose(
        "sales.email",
        f"decided-pending:{uuid.uuid4()}",
        {
            "room_id": room_a.id,
            "recipient": "lead2@example.com",
            "subject": "Follow-up",
            "body": "Hi",
        },
        proposer=Proposer(run_id=None, room_id=room_a.id, user_id=alice.user_id),
    )
    # Attach a pending draft directly to an already-decided item (needs_decision = FALSE).
    rooms_db.cur.execute(
        "UPDATE room_review_items SET operation_action_id = %s WHERE id = %s",
        (decided_item_pending_action, exp_rejected.id),
    )
    rooms_db.cur.connection.commit()

    inbox_items = approvals_router._pending(tenant, actor=alice)
    inbox_action_ids = {p["id"] for p in inbox_items if p["kind"] == "action"}
    assert unlinked_room_action in inbox_action_ids
    assert decided_item_pending_action in inbox_action_ids

    # 8. Admin-only member_decidable_action_kinds enables shared members to decide allow-listed
    #    plugin actions; non-admin members cannot configure it or clone it via duplicate_room.
    from robothor.rooms import definition as rooms_def

    monkeypatch.setattr(rooms_def, "_sync_schedule", lambda room: None)
    with pytest.raises(RoomForbidden):
        rooms_def.create_room_with_schedule(
            bob,
            kind="review",
            title="Unauthorized allow-list",
            instructions="Try to self-authorize plugin actions",
            review_schema=GENERIC_SCHEMA,
            member_decidable_action_kinds=["plugin.email"],
            agent_known=lambda _: True,
        )
    updated_room_a = rooms_def.apply_definition_change(
        alice,
        room_a.id,
        expected_rev=room_a.rev,
        changes={"member_decidable_action_kinds": ["plugin.email"]},
    )
    assert updated_room_a.settings["member_decidable_action_kinds"] == ["plugin.email"]

    plugin_action = ops.propose(
        "plugin.email",
        f"plugin-email:{uuid.uuid4()}",
        {"room_id": room_a.id, "subject": "Plugin outreach", "body": "Approved by member"},
        proposed_by="example-plugin",
        proposer=Proposer(run_id=None, room_id=room_a.id, user_id=alice.user_id),
    )
    plugin_item = review.upsert_item(
        tenant,
        room_a.id,
        external_key="plugin-allow-1",
        title="Plugin Allow-Listed Candidate",
        operation_action_id=plugin_action,
    )
    decided_plugin, _ = review.decide_item(
        bob,
        room_a.id,
        plugin_item.id,
        action_id="approve",
        expected_rev=1,
        field_updates={"fit_rating": 80, "trust_rating": 95},
    )
    assert decided_plugin.status == "approved"
    rooms_db.cur.execute("SELECT status FROM operation_actions WHERE id = %s", (plugin_action,))
    assert rooms_db.cur.fetchone()[0] == "approved"

    # Non-admin duplicate strips member_decidable_action_kinds so members cannot clone privileges.
    bob_copy = rooms_def.duplicate_room(bob, room_a.id)
    assert "member_decidable_action_kinds" not in bob_copy.settings

    # 9. Held items (decided_at set, needs_decision=True) CAN receive a replacement draft,
    #    which cancels the old pending draft and lets Approve authorize the new draft cleanly!
    old_hold_draft = ops.propose(
        "plugin.email",
        f"hold-old:{uuid.uuid4()}",
        {"room_id": room_a.id, "subject": "Draft v1", "body": "Initial text"},
        proposed_by="example-plugin",
        proposer=Proposer(run_id=None, room_id=room_a.id, user_id=alice.user_id),
    )
    hold_item = review.upsert_item(
        tenant,
        room_a.id,
        external_key="hold-replace-1",
        title="Hold Replace Candidate",
        operation_action_id=old_hold_draft,
    )
    held_item, _ = review.decide_item(
        bob,
        room_a.id,
        hold_item.id,
        action_id="hold",
        expected_rev=1,
        reason="Please rewrite intro",
    )
    assert held_item.status == "hold" and held_item.needs_decision is True

    new_hold_draft = ops.propose(
        "plugin.email",
        f"hold-new:{uuid.uuid4()}",
        {"room_id": room_a.id, "subject": "Draft v2", "body": "Improved text"},
        proposed_by="example-plugin",
        proposer=Proposer(run_id=None, room_id=room_a.id, user_id=alice.user_id),
    )
    replaced = review.upsert_item(
        tenant,
        room_a.id,
        external_key="hold-replace-1",
        title="Hold Replace Candidate",
        operation_action_id=new_hold_draft,
    )
    assert replaced.operation_action_id == new_hold_draft
    rooms_db.cur.execute("SELECT status FROM operation_actions WHERE id = %s", (old_hold_draft,))
    assert rooms_db.cur.fetchone()[0] == "cancelled"

    approved_held, _ = review.decide_item(
        bob,
        room_a.id,
        replaced.id,
        action_id="approve",
        expected_rev=replaced.rev,
        field_updates={"fit_rating": 80, "trust_rating": 95},
    )
    assert approved_held.status == "approved"
    rooms_db.cur.execute("SELECT status FROM operation_actions WHERE id = %s", (new_hold_draft,))
    assert rooms_db.cur.fetchone()[0] == "approved"

    # 10. Rejecting an expired plugin-proposed draft records the real human actor in operation_audit.
    exp_plugin_action = ops.propose(
        "plugin.email",
        f"exp-plugin:{uuid.uuid4()}",
        {"room_id": room_a.id, "subject": "Expired plugin", "body": "Old"},
        proposed_by="example-plugin",
        proposer=Proposer(run_id=None, room_id=room_a.id, user_id=alice.user_id),
    )
    exp_plugin_item = review.upsert_item(
        tenant,
        room_a.id,
        external_key="exp-plugin-1",
        title="Expired Plugin Item",
        operation_action_id=exp_plugin_action,
    )
    rooms_db.cur.execute(
        "UPDATE operation_actions SET expires_at = now() - interval '1 hour' WHERE id = %s",
        (exp_plugin_action,),
    )
    rooms_db.cur.connection.commit()
    review.decide_item(
        bob,
        room_a.id,
        exp_plugin_item.id,
        action_id="reject",
        expected_rev=1,
        reason="Expired plugin draft",
    )
    rooms_db.cur.execute(
        "SELECT actor FROM operation_audit WHERE entity_id = %s AND event = 'action.cancelled' "
        "ORDER BY created_at DESC LIMIT 1",
        (exp_plugin_action,),
    )
    assert rooms_db.cur.fetchone()[0] == f"member:{bob.user_id}"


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

    # Re-projecting a prospect after human Hold preserves the human decision (never reverts to 'new').
    p1_refreshed = sales_rw.project_prospect_to_review_room(
        tenant,
        sales_room.id,
        {
            "id": "p-1",
            "name": "Acme Bio (enriched)",
            "domain": "acme.example",
            "status": "qualified",
            "fit_score": 91.0,
        },
    )
    assert p1_refreshed.id == p1.id
    assert p1_refreshed.status == "hold"
    assert p1_refreshed.decided_by == bob.user_id

    # If the held prospect is later rejected directly in Sales, re-projection advances it to
    # 'rejected' (needs_decision=False) AND clears human Hold attribution so later recovery
    # re-qualification returns it cleanly to 'new' (needs_decision=True).
    p1_settled = sales_rw.project_prospect_to_review_room(
        tenant,
        sales_room.id,
        {
            "id": "p-1",
            "name": "Acme Bio (rejected in Sales)",
            "domain": "acme.example",
            "status": "rejected",
            "fit_score": 45.0,
        },
    )
    assert p1_settled.id == p1.id
    assert p1_settled.status == "rejected"
    assert p1_settled.needs_decision is False
    assert p1_settled.decided_by is None
    assert p1_settled.decided_at is None

    p1_recovered = sales_rw.project_prospect_to_review_room(
        tenant,
        sales_room.id,
        {
            "id": "p-1",
            "name": "Acme Bio (re-qualified)",
            "domain": "acme.example",
            "status": "qualified",
            "fit_score": 92.0,
        },
    )
    assert p1_recovered.status == "new"
    assert p1_recovered.needs_decision is True

    # Bulk Approve refuses items with a linked operation_action_id so unseen drafts are never approved in bulk!
    from robothor.operations.proposer import Proposer
    from robothor.operations.store import Operations

    monkeypatch.setattr(
        "robothor.operations.store.get_connection", committed_connection, raising=False
    )
    ops = Operations(tenant)
    linked_sales_action = ops.propose(
        "sales.email",
        f"bulk-sales-draft:{uuid.uuid4()}",
        {
            "room_id": sales_room.id,
            "recipient": "lead@example.com",
            "subject": "Hi",
            "body": "Body",
        },
        proposer=Proposer(run_id=None, room_id=sales_room.id, user_id=alice.user_id),
    )
    p_linked = sales_rw.project_prospect_to_review_room(
        tenant,
        sales_room.id,
        {
            "id": "pg-prospect-linked",
            "name": "Delta Labs",
            "domain": "delta.example.com",
            "status": "qualified",
            "fit_score": 89.0,
            "operation_action_id": linked_sales_action,
        },
    )
    bulk_approve_res = review.bulk_decide_items(
        alice,
        sales_room.id,
        items=[{"item_id": p_linked.id, "expected_rev": p_linked.rev}],
        action_id="approve",
    )
    assert bulk_approve_res["decided"] == []
    assert len(bulk_approve_res["errors"]) == 1
    assert "individually" in bulk_approve_res["errors"][0]["error"]
    rooms_db.cur.execute(
        "SELECT status FROM operation_actions WHERE id = %s", (linked_sales_action,)
    )
    assert rooms_db.cur.fetchone()[0] == "review"

    # Already-accepted sales prospect projects as 'approved' with needs_decision=False.
    p3 = sales_rw.project_prospect_to_review_room(
        tenant,
        sales_room.id,
        {
            "id": "pg-prospect-3",
            "name": "Gamma Clinic",
            "domain": "gamma.example.com",
            "status": "accepted",
            "fit_score": 95.0,
        },
    )
    assert p3.status == "approved"
    assert p3.needs_decision is False
