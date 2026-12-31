"""Bridge HTTP routes for Review List workspaces and single-line Inbox rollup.

Pure unit tests against TestClient with fake DAL/stores (no live Postgres).
Generic fixtures only.
"""

from __future__ import annotations

import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TENANT = "acme-tenant"
ALICE = str(uuid.uuid4())
VERA = str(uuid.uuid4())
DANA = str(uuid.uuid4())
ROOM_ID = str(uuid.uuid4())
ITEM_ID = str(uuid.uuid4())
VIEW_ID = str(uuid.uuid4())
ACTION_ID = str(uuid.uuid4())


@pytest.fixture(autouse=True)
def _signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from robothor.auth import tokens

    monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", "test-signing-key-32-bytes-minimum-ok!")
    monkeypatch.setattr(tokens, "_signing_key_cache", None)
    monkeypatch.setattr(tokens, "_signing_key_unavailable_until", None)


def _client(role: str, actor: str, *, tenant: str = TENANT):
    from bridge_service import app
    from fastapi.testclient import TestClient

    from robothor.auth import tokens

    client = TestClient(app)
    client.headers.update(
        {"Authorization": f"Bearer {tokens.issue_access_token(actor, tenant, role)}"}
    )
    return client


def _sample_item(rev: int = 1, status: str = "new") -> Any:
    from robothor.rooms.review import ReviewItem

    return ReviewItem(
        tenant_id=TENANT,
        id=ITEM_ID,
        room_id=ROOM_ID,
        external_key="cand-1",
        item_kind="example.candidate",
        title="Alice Example",
        subtitle="Instagram",
        status=status,
        needs_decision=status in {"new", "hold"},
        priority_score=84.0,
        fields={"score": 84.0, "channel": "Instagram"},
        suggested_fields={"fit_rating": 75},
        sections=[{"kind": "summary", "title": "Summary", "text": "Good match."}],
        operation_action_id=ACTION_ID,
        rev=rev,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def _sample_view() -> Any:
    from robothor.rooms.review import ReviewView

    return ReviewView(
        tenant_id=TENANT,
        id=VIEW_ID,
        room_id=ROOM_ID,
        name="Needs a decision",
        created_by=ALICE,
        filters=[{"field": "needs_decision", "op": "eq", "value": True}],
        sort=[{"field": "priority_score", "dir": "desc"}],
        columns=["score", "channel"],
        shared=False,
        is_default=True,
    )


def test_review_items_list_detail_and_decide_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    from routers import rooms as rooms_router

    from robothor.rooms import review
    from robothor.rooms.errors import RevisionConflict, RoomForbidden

    monkeypatch.setattr(rooms_router, "_audit", lambda *a, **kw: None)
    asked: dict[str, Any] = {}

    def page_items(actor: Any, rid: str, **kw: Any) -> Any:
        asked.update(kw)
        return review.ReviewPage(items=[_sample_item()], total=250, counts={"new": 250})

    monkeypatch.setattr(review, "page_items", page_items)
    monkeypatch.setattr(
        review,
        "get_linked_action",
        lambda tid, rid, aid: {
            "id": aid,
            "kind": "room.email",
            "status": "review",
            "payload": {"subject": "Real draft", "body": "Exact body"},
            "expiresAt": "2027-01-01T00:00:00Z",
            "decidedBy": None,
            "decidedAt": None,
        },
    )
    monkeypatch.setattr(
        review,
        "get_item",
        lambda actor, rid, iid: (
            _sample_item(),
            [
                {
                    "id": str(uuid.uuid4()),
                    "item_id": iid,
                    "item_rev": 1,
                    "action_id": "hold",
                    "from_status": "new",
                    "to_status": "hold",
                    "decided_by": ALICE,
                    "reason": "Check links",
                    "field_changes": {},
                    "operation_action_id": None,
                    "created_at": datetime.now(UTC),
                }
            ],
        ),
    )

    alice = _client("member", ALICE)
    resp = alice.get(f"/api/rooms/{ROOM_ID}/review/items")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["items"]) == 1
    assert (body["total"], body["counts"]) == (250, {"new": 250})
    alice.get(f"/api/rooms/{ROOM_ID}/review/items?offset=200")
    assert asked["offset"] == 200
    assert body["items"][0]["externalKey"] == "cand-1"

    detail = alice.get(f"/api/rooms/{ROOM_ID}/review/items/{ITEM_ID}")
    assert detail.status_code == 200
    assert detail.json()["item"]["id"] == ITEM_ID
    assert len(detail.json()["decisions"]) == 1

    # Human decision succeeds for non-admin member.
    def _decide(actor, rid, iid, *, action_id, expected_rev, reason="", field_updates=None):
        if actor.role == "viewer":
            raise RoomForbidden("viewer cannot decide")
        if expected_rev != 1:
            raise RevisionConflict(1)
        return _sample_item(rev=2, status="approved"), {
            "id": str(uuid.uuid4()),
            "item_id": iid,
            "item_rev": 2,
            "action_id": action_id,
            "from_status": "new",
            "to_status": "approved",
            "decided_by": actor.user_id,
            "reason": reason,
            "field_changes": dict(field_updates or {}),
            "operation_action_id": ACTION_ID,
            "created_at": datetime.now(UTC),
        }

    monkeypatch.setattr(review, "decide_item", _decide)

    ok = alice.post(
        f"/api/rooms/{ROOM_ID}/review/items/{ITEM_ID}/decide",
        json={
            "actionId": "approve",
            "expectedRev": 1,
            "reason": "Verified",
            "fields": {"fit_rating": 75},
        },
    )
    assert ok.status_code == 200
    assert ok.json()["item"]["status"] == "approved"
    assert ok.json()["item"]["rev"] == 2

    # Stale expectedRev -> 409 with currentRev.
    stale = alice.post(
        f"/api/rooms/{ROOM_ID}/review/items/{ITEM_ID}/decide",
        json={"actionId": "approve", "expectedRev": 99},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["currentRev"] == 1

    # Viewer -> 403.
    vera = _client("viewer", VERA)
    denied = vera.post(
        f"/api/rooms/{ROOM_ID}/review/items/{ITEM_ID}/decide",
        json={"actionId": "approve", "expectedRev": 1},
    )
    assert denied.status_code == 403


def test_a_refused_decision_says_what_to_do(monkeypatch: pytest.MonkeyPatch) -> None:
    from robothor.operations.store import Conflict, NotPermitted
    from robothor.rooms import review

    refusals = {
        "missing": review.ReviewRefused("Fit rating is required.", field="fit_rating"),
        "gone": review.DraftNotUndoable("This draft has already gone out."),
        "settled": Conflict("SELECT secret"),
        "kind": NotPermitted("SELECT secret"),
        "other": ValueError("SELECT secret"),
    }

    def decide(*args: Any, action_id: str, **kw: Any) -> Any:
        raise refusals[action_id]

    monkeypatch.setattr(review, "decide_item", decide)
    alice = _client("member", ALICE)
    said = {}
    for action in refusals:
        answer = alice.post(
            f"/api/rooms/{ROOM_ID}/review/items/{ITEM_ID}/decide",
            json={"actionId": action, "expectedRev": 1},
        )
        assert "secret" not in answer.text
        detail = answer.json()["detail"]
        said[action] = (answer.status_code, detail["field"], detail["message"])
    assert said["missing"] == (422, "fit_rating", "Fit rating is required.")
    assert said["gone"] == (409, None, "This draft has already gone out.")
    assert said["settled"][0] == 409
    assert said["kind"][0] == 403
    assert said["other"] == (422, None, "The request is not valid.")


def test_review_items_bulk_decide_route(monkeypatch: pytest.MonkeyPatch) -> None:
    from bridge_service import app
    from fastapi.testclient import TestClient
    from routers import rooms as rooms_router

    from robothor.auth import tokens
    from robothor.rooms import review

    monkeypatch.setattr(rooms_router, "_audit", lambda *a, **kw: None)

    second_id = str(uuid.uuid4())
    third_id = str(uuid.uuid4())
    captured: list[dict[str, Any]] = []

    def _bulk_decide(actor, rid, *, items, action_id, reason="", field_updates=None):
        captured.append(
            {
                "actor": actor,
                "room_id": rid,
                "items": items,
                "action_id": action_id,
                "reason": reason,
                "field_updates": field_updates,
            }
        )
        return {
            "decided": [
                {
                    "item_id": ITEM_ID,
                    "item": _sample_item(rev=2, status="hold"),
                    "decision": {
                        "id": str(uuid.uuid4()),
                        "item_id": ITEM_ID,
                        "item_rev": 2,
                        "action_id": action_id,
                        "from_status": "new",
                        "to_status": "hold",
                        "decided_by": actor.user_id,
                        "reason": reason,
                        "field_changes": dict(field_updates or {}),
                        "operation_action_id": ACTION_ID,
                        "created_at": datetime.now(UTC),
                    },
                }
            ],
            "conflicts": [{"item_id": second_id, "expected_rev": 1, "current_rev": 3}],
            "errors": [{"item_id": third_id, "error": "review item not found"}],
        }

    monkeypatch.setattr(review, "bulk_decide_items", _bulk_decide, raising=False)

    alice = _client("member", ALICE)
    ok = alice.post(
        f"/api/rooms/{ROOM_ID}/review/items/bulk-decide",
        json={
            "items": [
                {"itemId": ITEM_ID, "expectedRev": 1},
                {"itemId": second_id, "expectedRev": 1},
                {"itemId": third_id, "expectedRev": 1},
            ],
            "actionId": "hold",
            "reason": "Need verification",
            "fieldUpdates": {"fit_rating": 75},
        },
    )
    assert ok.status_code == 200
    body = ok.json()
    assert len(body["decided"]) == 1
    assert body["decided"][0]["itemId"] == ITEM_ID
    assert body["decided"][0]["item"]["status"] == "hold"
    assert body["decided"][0]["decision"]["actionId"] == "hold"
    assert body["conflicts"] == [{"itemId": second_id, "expectedRev": 1, "currentRev": 3}]
    assert body["errors"] == [{"itemId": third_id, "error": "review item not found"}]
    assert captured[0]["items"] == [
        {"item_id": ITEM_ID, "expected_rev": 1},
        {"item_id": second_id, "expected_rev": 1},
        {"item_id": third_id, "expected_rev": 1},
    ]
    assert captured[0]["field_updates"] == {"fit_rating": 75}

    # Empty items -> HTTP 400.
    empty = alice.post(
        f"/api/rooms/{ROOM_ID}/review/items/bulk-decide",
        json={"items": [], "actionId": "hold", "reason": "Empty"},
    )
    assert empty.status_code == 400

    # >100 items -> HTTP 400.
    too_many = alice.post(
        f"/api/rooms/{ROOM_ID}/review/items/bulk-decide",
        json={
            "items": [{"itemId": str(uuid.uuid4()), "expectedRev": 1} for _ in range(101)],
            "actionId": "hold",
            "reason": "Too many",
        },
    )
    assert too_many.status_code == 400

    # Viewer -> HTTP 403.
    vera = _client("viewer", VERA)
    viewer_resp = vera.post(
        f"/api/rooms/{ROOM_ID}/review/items/bulk-decide",
        json={"items": [{"itemId": ITEM_ID, "expectedRev": 1}], "actionId": "hold", "reason": "No"},
    )
    assert viewer_resp.status_code == 403

    # Service token -> HTTP 403.
    svc_client = TestClient(app)
    svc_client.headers.update(
        {
            "Authorization": (
                f"Bearer {tokens.issue_service_token('example-worker', TENANT, agent_id='example-worker')}"
            )
        }
    )
    svc_resp = svc_client.post(
        f"/api/rooms/{ROOM_ID}/review/items/bulk-decide",
        json={"items": [{"itemId": ITEM_ID, "expectedRev": 1}], "actionId": "hold", "reason": "No"},
    )
    assert svc_resp.status_code == 403


def test_review_views_crud_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    from routers import rooms as rooms_router

    from robothor.rooms import review

    monkeypatch.setattr(rooms_router, "_audit", lambda *a, **kw: None)
    monkeypatch.setattr(review, "list_views", lambda actor, rid: [_sample_view()])
    monkeypatch.setattr(review, "create_view", lambda actor, rid, **kw: _sample_view())
    monkeypatch.setattr(review, "update_view", lambda actor, rid, vid, **kw: _sample_view())
    monkeypatch.setattr(review, "delete_view", lambda actor, rid, vid: None)
    monkeypatch.setattr(
        review,
        "get_suggested_view",
        lambda actor, rid: {"filters": [], "sort": [], "search": "doctor", "label": "Doctors"},
    )
    monkeypatch.setattr(review, "clear_suggested_view", lambda actor, rid: None)

    alice = _client("member", ALICE)
    assert alice.get(f"/api/rooms/{ROOM_ID}/review/views").status_code == 200
    sv = alice.get(f"/api/rooms/{ROOM_ID}/review/suggested-view")
    assert sv.status_code == 200
    assert sv.json()["suggestedView"]["label"] == "Doctors"
    assert alice.delete(f"/api/rooms/{ROOM_ID}/review/suggested-view").status_code == 200
    created = alice.post(
        f"/api/rooms/{ROOM_ID}/review/views",
        json={"name": "Needs a decision", "filters": [], "sort": [], "columns": ["score"]},
    )
    assert created.status_code == 201
    assert created.json()["name"] == "Needs a decision"

    updated = alice.patch(
        f"/api/rooms/{ROOM_ID}/review/views/{VIEW_ID}",
        json={"name": "Priority"},
    )
    assert updated.status_code == 200

    deleted = alice.delete(f"/api/rooms/{ROOM_ID}/review/views/{VIEW_ID}")
    assert deleted.status_code == 200


def test_approvals_rolls_up_review_lists_into_single_line_for_member_and_operator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from routers import approvals

    from robothor.rooms import review

    summary = {
        "kind": "review_summary",
        "id": ROOM_ID,
        "room_id": ROOM_ID,
        "run_id": "",
        "agent_id": "",
        "question": "Creators to review: 12 items need a decision",
        "detail": f"/?v=work&room={ROOM_ID}",
        "pending_count": 12,
        "link": f"/?v=work&room={ROOM_ID}",
        "options": [],
        "expires_at": None,
        "created_at": datetime.now(UTC).isoformat(),
        "mine": True,
    }

    monkeypatch.setattr(approvals, "list_member_actions", lambda me: [])
    monkeypatch.setattr(review, "inbox_summaries", lambda actor: [summary])
    monkeypatch.setattr(review, "review_linked_action_ids", lambda tid: {ACTION_ID})
    monkeypatch.setattr(approvals, "list_pending_approvals", lambda **kw: [])
    monkeypatch.setattr(approvals, "list_pending_questions", lambda **kw: [])

    class _OpsWithReviewAction:
        def __init__(self, tenant_id: str) -> None:
            self.tenant_id = tenant_id

        def list_review(self, **kw: Any) -> list[dict[str, Any]]:
            # One action owned by the review room (must be suppressed from flat Inbox)
            # and one regular action outside any review room (must remain visible).
            return [
                {
                    "id": ACTION_ID,
                    "kind": "plugin.email",
                    "room_id": ROOM_ID,
                    "payload": {"subject": "Draft 1", "body": "Hi"},
                    "created_at": datetime.now(UTC),
                    "expires_at": datetime.now(UTC),
                },
                {
                    "id": str(uuid.uuid4()),
                    "kind": "sales.email",
                    "room_id": None,
                    "payload": {"subject": "Regular", "body": "Hello"},
                    "created_at": datetime.now(UTC),
                    "expires_at": datetime.now(UTC),
                },
            ]

    monkeypatch.setattr(approvals, "Operations", _OpsWithReviewAction)

    # Non-admin member gets ONLY the single review_summary line (never operator actions!).
    alice = _client("member", ALICE)
    m_resp = alice.get("/api/approvals")
    assert m_resp.status_code == 200
    m_body = m_resp.json()
    assert m_body["scope"] == "own"
    assert m_body["count"] == 1
    assert m_body["pending"][0]["kind"] == "review_summary"
    assert m_body["pending"][0]["pending_count"] == 12

    # Operator gets the regular action + ONE review_summary (NOT the individual review-room action!).
    dana = _client("admin", DANA)
    o_resp = dana.get("/api/approvals")
    assert o_resp.status_code == 200
    o_body = o_resp.json()
    kinds = sorted(p["kind"] for p in o_body["pending"])
    assert kinds == ["action", "review_summary"]
    assert all(p["id"] != ACTION_ID for p in o_body["pending"])
