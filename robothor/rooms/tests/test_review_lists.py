"""Review list workspaces (``rooms.kind = 'review'``): schema, access, decisions, tools.

Pure unit tests (no live database required). Generic fixtures only.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from robothor.rooms import access, dal, definition, models
from robothor.rooms.access import Actor
from robothor.rooms.errors import RevisionConflict, RoomForbidden, RoomNotFound
from robothor.rooms.keys import room_session_key
from robothor.rooms.models import Room, RoomMember

TENANT = "test-tenant"
OTHER_TENANT = "other-tenant"
ROOM_ID = str(uuid.uuid4())
ITEM_ID = str(uuid.uuid4())
ACTION_ID = str(uuid.uuid4())
ALICE = str(uuid.uuid4())
BOB = str(uuid.uuid4())
VERA = str(uuid.uuid4())
DANA = str(uuid.uuid4())


def _valid_schema(**overrides: Any) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "item_kind": "example.candidate",
        "columns": [
            {
                "key": "score",
                "label": "Score",
                "type": "number",
                "sortable": True,
                "filterable": True,
            },
            {
                "key": "channel",
                "label": "Channel",
                "type": "text",
                "sortable": True,
                "filterable": True,
            },
            {
                "key": "category",
                "label": "Category",
                "type": "badge",
                "sortable": False,
                "filterable": True,
            },
        ],
        "statuses": [
            {"id": "new", "label": "New", "needs_decision": True},
            {"id": "hold", "label": "Hold", "needs_decision": True},
            {"id": "approved", "label": "Approved", "needs_decision": False},
            {"id": "rejected", "label": "Rejected", "needs_decision": False},
        ],
        "editable_fields": [
            {
                "key": "fit_rating",
                "label": "Fit rating",
                "type": "select",
                "options": [0, 25, 50, 75, 100],
            },
            {
                "key": "quality_rating",
                "label": "Quality rating",
                "type": "select",
                "options": [0, 50, 100],
            },
        ],
        "actions": [
            {
                "id": "approve",
                "label": "Approve",
                "style": "primary",
                "next_status": "approved",
                "requires_reason": False,
                "requires_fields": ["fit_rating", "quality_rating"],
                "approves_action": True,
            },
            {
                "id": "hold",
                "label": "Hold",
                "style": "secondary",
                "next_status": "hold",
                "requires_reason": True,
            },
            {
                "id": "reject",
                "label": "Reject",
                "style": "destructive",
                "next_status": "rejected",
                "requires_reason": True,
                "cancels_action": True,
            },
        ],
    }
    schema.update(overrides)
    return schema


def _review_room(**overrides: Any) -> Room:
    fields: dict[str, Any] = {
        "tenant_id": TENANT,
        "id": ROOM_ID,
        "kind": "review",
        "title": "Items to review",
        "agent_id": "main",
        "session_key": room_session_key("main", ROOM_ID),
        "created_by": DANA,
        "settings": {
            "review_schema": _valid_schema(),
            "default_action_expiry_seconds": 604800,
        },
    }
    fields.update(overrides)
    return Room(**fields)


# ─── models & access ─────────────────────────────────────────────────────


def test_review_kind_and_settings_keys_registered() -> None:
    assert "review" in models.KINDS
    assert "review" in definition.CREATABLE_KINDS
    assert "review_schema" in models.SETTINGS_KEYS
    assert "default_action_expiry_seconds" in models.SETTINGS_KEYS


def test_access_grants_decide_review_to_shared_assigned_admin_only() -> None:
    assert "decide_review" in access.ACTIONS
    assert "manage_views" in access.ACTIONS
    assert access.can("shared", "decide_review") is True
    assert access.can("assigned", "decide_review") is True
    assert access.can("admin", "decide_review") is True
    assert access.can("viewer", "decide_review") is False
    assert access.can("none", "decide_review") is False
    # Archived workspaces never permit new decisions.
    assert access.can("assigned", "decide_review", archived=True) is False
    assert access.can("admin", "decide_review", archived=True) is False


# ─── schema & section validation ─────────────────────────────────────────


def test_validate_review_schema_accepts_valid_and_rejects_bad() -> None:
    from robothor.rooms import review

    clean = review.validate_review_schema(_valid_schema())
    assert clean["item_kind"] == "example.candidate"
    assert [a["id"] for a in clean["actions"]] == ["approve", "hold", "reject"]

    # Bad column type
    bad_col = _valid_schema(columns=[{"key": "x", "label": "X", "type": "script"}])
    with pytest.raises(ValueError, match="column"):
        review.validate_review_schema(bad_col)

    # Duplicate action ids
    dup_act = _valid_schema(
        actions=[
            {"id": "approve", "label": "Approve", "style": "primary", "next_status": "approved"},
            {
                "id": "approve",
                "label": "Also Approve",
                "style": "primary",
                "next_status": "approved",
            },
        ]
    )
    with pytest.raises(ValueError, match="duplicate"):
        review.validate_review_schema(dup_act)

    # Action next_status must exist in declared statuses
    bad_status = _valid_schema(
        actions=[{"id": "ship", "label": "Ship", "style": "primary", "next_status": "nonexistent"}]
    )
    with pytest.raises(ValueError, match="status"):
        review.validate_review_schema(bad_status)

    # At least one status must have needs_decision=True
    no_pending_status = _valid_schema(
        statuses=[
            {"id": "new", "label": "New", "needs_decision": False},
            {"id": "approved", "label": "Approved", "needs_decision": False},
        ],
        actions=[
            {"id": "approve", "label": "Approve", "style": "primary", "next_status": "approved"}
        ],
    )
    with pytest.raises(ValueError, match="needs_decision"):
        review.validate_review_schema(no_pending_status)

    # Expiry bounds (5 min to 7 days)
    assert review.validate_action_expiry(604800) == 604800
    with pytest.raises(ValueError):
        review.validate_action_expiry(60)
    with pytest.raises(ValueError):
        review.validate_action_expiry(604801)


def test_validate_sections_allows_structured_blocks_and_refuses_unknown() -> None:
    from robothor.rooms import review

    valid = [
        {"kind": "summary", "title": "Overview", "text": "Strong alignment with criteria."},
        {"kind": "reasons", "title": "Why", "items": ["US audience 74%", "Engagement 3.8%"]},
        {
            "kind": "evidence_links",
            "title": "Evidence",
            "links": [{"label": "Recent post", "url": "https://example.com/p/1"}],
        },
        {
            "kind": "draft_email",
            "title": "Outreach draft",
            "from": "assistant@example.com",
            "reply_to": "reviewer@example.com",
            "to": ["alice@example.com"],
            "subject": "Partnership inquiry",
            "body": "Hello Alice,\nWe enjoyed your recent post.",
        },
    ]
    assert len(review.validate_sections(valid)) == 4

    with pytest.raises(ValueError, match="section"):
        review.validate_sections([{"kind": "raw_html", "html": "<script>alert(1)</script>"}])


# ─── filtering & sorting ─────────────────────────────────────────────────


def test_filter_and_sort_items_evaluates_predicates_safely() -> None:
    from robothor.rooms import review

    schema = _valid_schema()
    items = [
        review.ReviewItem(
            tenant_id=TENANT,
            id=str(uuid.uuid4()),
            room_id=ROOM_ID,
            external_key="c1",
            item_kind="example.candidate",
            title="Alice Smith",
            subtitle="Instagram",
            status="new",
            needs_decision=True,
            priority_score=84.0,
            fields={"score": 84.0, "channel": "Instagram", "category": "Clinician"},
        ),
        review.ReviewItem(
            tenant_id=TENANT,
            id=str(uuid.uuid4()),
            room_id=ROOM_ID,
            external_key="c2",
            item_kind="example.candidate",
            title="Bob Lee",
            subtitle="TikTok",
            status="new",
            needs_decision=True,
            priority_score=72.0,
            fields={"score": 72.0, "channel": "TikTok", "category": "Clinician"},
        ),
        review.ReviewItem(
            tenant_id=TENANT,
            id=str(uuid.uuid4()),
            room_id=ROOM_ID,
            external_key="c3",
            item_kind="example.candidate",
            title="Carol Cruz",
            subtitle="Instagram",
            status="hold",
            needs_decision=True,
            priority_score=91.0,
            fields={"score": 91.0, "channel": "Instagram", "category": "Fitness"},
        ),
    ]

    filtered = review.apply_query(
        items,
        schema,
        filters=[
            {"field": "category", "op": "eq", "value": "Clinician"},
            {"field": "score", "op": "gte", "value": 75},
        ],
        sort=[{"field": "score", "dir": "desc"}],
    )
    assert [it.external_key for it in filtered] == ["c1"]

    # Unknown filter field is refused, never silently ignored.
    with pytest.raises(ValueError, match="filter"):
        review.apply_query(
            items, schema, filters=[{"field": "secret_col", "op": "eq", "value": "x"}]
        )


# ─── human-only decision mechanics ───────────────────────────────────────


class _FakeReviewStore:
    """In-memory backing store exercising decide_item and upsert_item contracts."""

    def __init__(self, room: Room, members: dict[str, RoomMember]) -> None:
        self.room = room
        self.members = members
        self.items: dict[str, Any] = {}
        self.decisions: list[dict[str, Any]] = []
        self.events: list[tuple[str, str, dict[str, Any]]] = []
        self.action_decisions: list[tuple[str, bool, str]] = []
        self.action_cancels: list[tuple[str, str, str]] = []


def _patch_review_deps(monkeypatch: pytest.MonkeyPatch, store: _FakeReviewStore) -> None:
    from robothor.rooms import review

    monkeypatch.setattr(
        dal,
        "get_room",
        lambda tid, rid: (
            store.room if tid == store.room.tenant_id and rid == store.room.id else None
        ),
    )
    monkeypatch.setattr(
        dal,
        "get_member",
        lambda tid, rid, uid: (
            store.members.get(uid) if tid == store.room.tenant_id and rid == store.room.id else None
        ),
    )
    monkeypatch.setattr(review, "_fetch_item", lambda tid, rid, iid: store.items.get(iid))
    monkeypatch.setattr(
        review,
        "_fetch_item_by_key",
        lambda tid, rid, key: next(
            (v for v in store.items.values() if v.external_key == key), None
        ),
    )

    def _save_item(item: Any, *, expected_rev: int | None = None) -> Any:
        if expected_rev is not None:
            cur = store.items.get(item.id)
            if cur is None or cur.rev != expected_rev:
                raise RevisionConflict(cur.rev if cur else 0)
        store.items[item.id] = item
        return item

    def _record_decision(
        item: Any,
        *,
        action_id: str,
        from_status: str,
        to_status: str,
        decided_by: str,
        reason: str,
        field_changes: dict[str, Any],
        operation_action_id: str | None,
    ) -> dict[str, Any]:
        store.items[item.id] = item
        row = {
            "id": str(uuid.uuid4()),
            "item_id": item.id,
            "item_rev": item.rev,
            "action_id": action_id,
            "from_status": from_status,
            "to_status": to_status,
            "decided_by": decided_by,
            "reason": reason,
            "field_changes": field_changes,
            "operation_action_id": operation_action_id,
            "created_at": datetime.now(UTC).isoformat(),
        }
        store.decisions.append(row)
        return row

    def _execute_decision_tx(
        *,
        actor: Any,
        room_id: str,
        item_id: str,
        schema: Any,
        action_spec: Any,
        action_id: str,
        expected_rev: int,
        clean_reason: str,
        field_updates: Any,
        actor_str: str,
        allow_linked_action_approval: bool = True,
    ) -> tuple[Any, Any, dict[str, Any], dict[str, Any] | None]:
        item = store.items.get(item_id)
        if item is None or item.room_id != room_id:
            raise RoomNotFound(f"review item {item_id!r} not found")
        if item.rev != expected_rev:
            raise RevisionConflict(item.rev)
        if (
            not allow_linked_action_approval
            and action_spec.get("approves_action")
            and item.operation_action_id
        ):
            raise ValueError(
                "Items with a linked draft must be approved individually after reviewing "
                "the exact action payload"
            )
        updated, field_changes = review._build_updated_item(
            item,
            schema=schema,
            action_spec=action_spec,
            action_id=action_id,
            actor_user_id=actor.user_id,
            field_updates=field_updates,
        )
        decision_row = _record_decision(
            updated,
            action_id=action_id,
            from_status=item.status,
            to_status=updated.status,
            decided_by=actor.user_id,
            reason=clean_reason,
            field_changes=field_changes,
            operation_action_id=item.operation_action_id,
        )
        if item.operation_action_id:
            if action_spec.get("approves_action"):
                store.action_decisions.append((item.operation_action_id, True, actor_str))
            elif action_spec.get("cancels_action"):
                store.action_cancels.append(
                    (
                        item.operation_action_id,
                        clean_reason or f"review action {action_id}",
                        actor_str,
                    )
                )
        return item, updated, decision_row, None

    monkeypatch.setattr(review, "_validate_linked_action", lambda tid, rid, aid: None)
    monkeypatch.setattr(review, "_save_item", _save_item)
    monkeypatch.setattr(review, "_record_decision", _record_decision)
    monkeypatch.setattr(review, "_execute_decision_tx", _execute_decision_tx)
    monkeypatch.setattr(
        review,
        "_decide_linked_action",
        lambda tid, rid, iid, aid, approved, actor_str, **kw: store.action_decisions.append(
            (aid, approved, actor_str)
        ),
    )
    monkeypatch.setattr(
        review,
        "_cancel_linked_action",
        lambda tid, aid, reason, actor_str, **kw: store.action_cancels.append(
            (aid, reason, actor_str)
        ),
    )
    monkeypatch.setattr(
        review,
        "_publish_event",
        lambda stream, event_type, payload, tenant_id: store.events.append(
            (stream, event_type, payload)
        ),
    )


def test_decide_item_enforces_human_access_rev_lock_required_fields_and_action_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from robothor.rooms import review

    room = _review_room()
    members = {
        ALICE: RoomMember(tenant_id=TENANT, room_id=ROOM_ID, user_id=ALICE, assigned=False),
        VERA: RoomMember(tenant_id=TENANT, room_id=ROOM_ID, user_id=VERA, assigned=False),
    }
    store = _FakeReviewStore(room, members)
    _patch_review_deps(monkeypatch, store)

    # Agent upserts item with AI-suggested fields and a linked draft action.
    created = review.upsert_item(
        TENANT,
        ROOM_ID,
        external_key="cand-1",
        title="Alice Example",
        subtitle="Instagram",
        status="new",
        priority_score=84.0,
        fields={"score": 84.0, "channel": "Instagram", "category": "Clinician"},
        suggested_fields={"fit_rating": 75, "quality_rating": 100},
        sections=[{"kind": "summary", "title": "Summary", "text": "Strong fit."}],
        operation_action_id=ACTION_ID,
    )
    assert created.rev == 1
    assert created.needs_decision is True
    assert "fit_rating" not in created.fields  # AI suggestions stay separate!

    # Service identity cannot decide.
    service_actor = Actor(user_id=ALICE, role="admin", tenant_id=TENANT, is_service=True)
    with pytest.raises(RoomNotFound):
        review.decide_item(service_actor, ROOM_ID, created.id, action_id="approve", expected_rev=1)

    # Viewer cannot decide.
    viewer = Actor(user_id=VERA, role="viewer", tenant_id=TENANT)
    with pytest.raises(RoomForbidden):
        review.decide_item(viewer, ROOM_ID, created.id, action_id="approve", expected_rev=1)

    # Shared member Alice cannot approve before confirming required human fields (AI suggestion alone is insufficient!).
    alice = Actor(user_id=ALICE, role="member", tenant_id=TENANT)
    with pytest.raises(ValueError, match="Fit rating is required"):
        review.decide_item(alice, ROOM_ID, created.id, action_id="approve", expected_rev=1)

    # Stale expected_rev is refused with RevisionConflict.
    with pytest.raises(RevisionConflict) as exc_info:
        review.decide_item(
            alice,
            ROOM_ID,
            created.id,
            action_id="approve",
            expected_rev=99,
            field_updates={"fit_rating": 75, "quality_rating": 100},
        )
    assert exc_info.value.current_rev == 1

    # Hold requires a reason.
    with pytest.raises(ValueError, match="reason"):
        review.decide_item(alice, ROOM_ID, created.id, action_id="hold", expected_rev=1, reason="")

    # Non-admin member Alice accepts ratings & clicks Approve -> approves linked operation_action as member:<id>.
    updated, decision = review.decide_item(
        alice,
        ROOM_ID,
        created.id,
        action_id="approve",
        expected_rev=1,
        field_updates={"fit_rating": 75, "quality_rating": 100},
        reason="Posts match campaign criteria",
    )
    assert updated.status == "approved"
    assert updated.needs_decision is False
    assert updated.rev == 2
    assert updated.fields["fit_rating"] == 75
    assert updated.decided_by == ALICE
    assert decision["action_id"] == "approve"
    assert store.action_decisions == [(ACTION_ID, True, f"member:{ALICE}")]
    assert any(ev[1] == "room.review_decision" for ev in store.events)


def test_upsert_item_preserves_human_fields_and_cancels_superseded_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from robothor.rooms import review

    room = _review_room()
    members = {ALICE: RoomMember(tenant_id=TENANT, room_id=ROOM_ID, user_id=ALICE, assigned=False)}
    store = _FakeReviewStore(room, members)
    _patch_review_deps(monkeypatch, store)

    # Agent passing human-editable fields directly in `fields` is stripped unless allow_editable_fields=True.
    first = review.upsert_item(
        TENANT,
        ROOM_ID,
        external_key="cand-2",
        title="Bob Example",
        status="new",
        fields={"score": 78.0, "fit_rating": 100},
        suggested_fields={"fit_rating": 50},
        operation_action_id=ACTION_ID,
    )
    assert "fit_rating" not in first.fields

    # Trusted sync with allow_editable_fields=True stores human-confirmed rating.
    confirmed = review.upsert_item(
        TENANT,
        ROOM_ID,
        external_key="cand-2",
        title="Bob Example",
        fields={"score": 78.0, "fit_rating": 75},
        allow_editable_fields=True,
    )
    assert confirmed.fields["fit_rating"] == 75
    # Omitting operation_action_id preserves the existing linked action without cancelling it!
    assert confirmed.operation_action_id == ACTION_ID
    assert store.action_cancels == []

    # Agent refresh attempting to overwrite fit_rating cannot clobber human value;
    # passing a NEW operation_action_id cancels the superseded action.
    new_action_id = str(uuid.uuid4())
    second = review.upsert_item(
        TENANT,
        ROOM_ID,
        external_key="cand-2",
        title="Bob Example",
        status="new",
        fields={"score": 81.0, "fit_rating": 0},
        suggested_fields={"fit_rating": 75},
        operation_action_id=new_action_id,
    )
    assert second.id == first.id
    assert second.rev == 3
    assert second.fields["fit_rating"] == 75
    assert second.fields["score"] == 81.0
    assert store.action_cancels and store.action_cancels[0][0] == ACTION_ID


def test_validate_sections_rejects_malformed_shapes() -> None:
    from robothor.rooms import review

    # Valid shapes pass cleanly.
    valid = review.validate_sections(
        [
            {"kind": "summary", "text": "Good fit"},
            {"kind": "reasons", "items": ["Reason 1"]},
            {
                "kind": "evidence_links",
                "links": [{"label": "Post", "url": "https://example.com/1"}],
            },
            {"kind": "metrics", "items": [{"label": "Score", "value": 84}]},
            {"kind": "key_value", "rows": [{"label": "Channel", "value": "IG"}]},
            {"kind": "draft_email", "body": "Hello", "to": ["a@example.com"]},
            {"kind": "markdown", "content": "# Heading"},
        ]
    )
    assert len(valid) == 7

    # Malformed shapes raise clear ValueError instead of crashing the UI.
    for bad in (
        [{"kind": "key_value", "items": [{"label": "x", "value": "y"}]}],
        [{"kind": "evidence_links", "links": [{"label": "Bad", "url": "javascript:alert(1)"}]}],
        [{"kind": "metrics", "items": "not-a-list"}],
        [{"kind": "reasons", "items": [123]}],
        [{"kind": "draft_email", "subject": "missing body"}],
        [{"kind": "summary", "text": 42}],
    ):
        with pytest.raises(ValueError):
            review.validate_sections(bad)


def test_upsert_item_preserves_human_decision_and_blocks_agent_decision_statuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from robothor.rooms import review

    room = _review_room()
    members = {ALICE: RoomMember(tenant_id=TENANT, room_id=ROOM_ID, user_id=ALICE, assigned=False)}
    store = _FakeReviewStore(room, members)
    _patch_review_deps(monkeypatch, store)

    # Agents cannot upsert directly into decision-only or terminal statuses.
    for forbidden in ("approved", "rejected", "hold"):
        with pytest.raises(ValueError, match="cannot set decision status"):
            review.upsert_item(
                TENANT,
                ROOM_ID,
                external_key=f"bad-{forbidden}",
                title="Agent Bypass",
                status=forbidden,
            )

    created = review.upsert_item(
        TENANT,
        ROOM_ID,
        external_key="cand-keep-decision",
        title="Carol Example",
        fields={"score": 90.0},
    )
    alice = Actor(user_id=ALICE, role="member", tenant_id=TENANT)
    approved, _ = review.decide_item(
        alice,
        ROOM_ID,
        created.id,
        action_id="approve",
        expected_rev=1,
        field_updates={"fit_rating": 100, "quality_rating": 100},
    )
    assert approved.status == "approved"
    assert approved.needs_decision is False

    # Subsequent agent refresh (with default status=None or explicit status="new") preserves decision.
    refreshed = review.upsert_item(
        TENANT,
        ROOM_ID,
        external_key="cand-keep-decision",
        title="Carol Example (updated evidence)",
        status="new",
        fields={"score": 92.0},
    )
    assert refreshed.status == "approved"
    assert refreshed.needs_decision is False
    assert refreshed.decided_by == ALICE
    assert refreshed.decided_at is not None
    assert refreshed.fields["fit_rating"] == 100
    assert refreshed.fields["score"] == 92.0


def test_room_review_upsert_item_enforces_bound_room_for_unattended_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from robothor.engine.tools.dispatch import ToolContext
    from robothor.engine.tools.handlers import room_review
    from robothor.rooms.run_context import RoomRun, room_run_scope

    room = _review_room()
    store = _FakeReviewStore(room, {})
    _patch_review_deps(monkeypatch, store)

    unattended_ctx = ToolContext(agent_id="main", tenant_id=TENANT, user_id="", user_role="")
    other_room_id = str(uuid.uuid4())

    # No bound room -> refused.
    res_unbound = asyncio.run(
        room_review.HANDLERS["room_review_upsert_item"](
            {"room_id": ROOM_ID, "external_key": "k1", "title": "Item 1"},
            unattended_ctx,
        )
    )
    assert "error" in res_unbound
    assert not store.items

    # Bound to ROOM_ID but trying to write into OTHER room -> refused.
    from robothor.rooms import definition

    monkeypatch.setattr(definition, "run_as_actor", lambda tid, r: None)
    bound_run = RoomRun.for_session(TENANT, f"agent:main:room:{ROOM_ID}")
    with room_run_scope(bound_run):
        res_cross = asyncio.run(
            room_review.HANDLERS["room_review_upsert_item"](
                {"room_id": other_room_id, "external_key": "k2", "title": "Cross Room"},
                unattended_ctx,
            )
        )
        assert "error" in res_cross

        # Writing into its own bound review workspace succeeds.
        res_own = asyncio.run(
            room_review.HANDLERS["room_review_upsert_item"](
                {"external_key": "k3", "title": "Own Room Item"},
                unattended_ctx,
            )
        )
        assert res_own.get("ok") is True
        assert res_own["item"]["status"] == "new"


def test_ui_context_accepts_ui_payload_end_to_end_to_speaker_and_get_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from robothor.engine import chat_rooms
    from robothor.engine.tools.dispatch import ToolContext
    from robothor.engine.tools.handlers import room_review
    from robothor.rooms import review

    room = _review_room()
    members = {ALICE: RoomMember(tenant_id=TENANT, room_id=ROOM_ID, user_id=ALICE, assigned=False)}
    store = _FakeReviewStore(room, members)
    _patch_review_deps(monkeypatch, store)
    monkeypatch.setattr(review, "_list_decisions", lambda tid, rid, iid: [])

    item = review.upsert_item(TENANT, ROOM_ID, external_key="ui-1", title="UI Focus Item")

    # Both canonical snake_case (new UI) and camelCase aliases normalize cleanly.
    for ui_payload in (
        {
            "workspace_kind": "review",
            "selected_item_id": item.id,
            "view_id": "view-1",
            "filters": [{"field": "score", "op": "gte", "value": 75}],
            "sort": [{"field": "score", "dir": "desc"}],
            "search": "clinician",
        },
        {
            "workspaceKind": "review",
            "selectedItemId": item.id,
            "activeViewId": "view-1",
            "activeFilters": [{"field": "score", "op": "gte", "value": 75}],
            "activeSort": [{"field": "score", "dir": "desc"}],
            "search": "clinician",
        },
    ):
        parsed = chat_rooms._ui_context({"ui_context": ui_payload})
        assert parsed is not None
        assert parsed["selected_item_id"] == item.id
        assert parsed["view_id"] == "view-1"
        assert parsed["search"] == "clinician"
        assert isinstance(parsed["filters"], list) and len(parsed["filters"]) == 1
        assert isinstance(parsed["sort"], list) and len(parsed["sort"]) == 1

        target = chat_rooms.ChatTarget(room.session_key, room, ui_context=parsed)
        prompt = target.speaker("Alice", "Summarize this item")
        assert f"selected_item_id={item.id}" in prompt
        assert "view_id=view-1" in prompt
        assert "search='clinician'" in prompt
        assert "[Alice] Summarize this item" in prompt

        # room_review_get_item without item_id reads selected_item_id from room_scope!
        ctx = ToolContext(agent_id="main", tenant_id=TENANT, user_id=ALICE, user_role="member")
        with chat_rooms.room_scope(target):
            got = asyncio.run(room_review.HANDLERS["room_review_get_item"]({}, ctx))
        assert got["item"]["id"] == item.id
        assert got["item"]["title"] == "UI Focus Item"


def test_review_room_default_action_expiry_helper() -> None:
    from robothor.rooms import review

    room_default = Room(
        tenant_id=TENANT,
        id=ROOM_ID,
        kind="review",
        title="Default expiry",
        agent_id="main",
        session_key=f"agent:main:room:{ROOM_ID}",
        created_by=ALICE,
        settings={"review_schema": _review_room().settings["review_schema"]},
    )
    assert review.action_expiry_seconds(room_default) == review.DEFAULT_ACTION_EXPIRY_SECONDS
    room_custom = Room(
        tenant_id=TENANT,
        id=ROOM_ID,
        kind="review",
        title="Custom",
        agent_id="main",
        session_key=f"agent:main:room:{ROOM_ID}",
        created_by=ALICE,
        settings={
            "review_schema": _review_room().settings["review_schema"],
            "default_action_expiry_seconds": 604800,
        },
    )
    assert review.action_expiry_seconds(room_custom) == 604800


def test_bulk_decide_items_succeeds_partially_with_conflicts_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from robothor.rooms import review

    assert "bulk_decide_items" in review.__all__

    room = _review_room()
    members = {
        ALICE: RoomMember(tenant_id=TENANT, room_id=ROOM_ID, user_id=ALICE, assigned=False),
    }
    store = _FakeReviewStore(room, members)
    _patch_review_deps(monkeypatch, store)

    action_1 = str(uuid.uuid4())
    action_2 = str(uuid.uuid4())
    item_ok = review.upsert_item(
        TENANT,
        ROOM_ID,
        external_key="bulk-1",
        title="Alice Example",
        status="new",
        priority_score=88.0,
        fields={"score": 88.0, "channel": "Instagram", "fit_rating": 75, "quality_rating": 100},
        allow_editable_fields=True,
    )
    item_linked = review.upsert_item(
        TENANT,
        ROOM_ID,
        external_key="bulk-linked",
        title="Linked Draft Example",
        status="new",
        priority_score=85.0,
        fields={"score": 85.0, "channel": "Instagram", "fit_rating": 75, "quality_rating": 100},
        operation_action_id=action_1,
        allow_editable_fields=True,
    )
    item_stale = review.upsert_item(
        TENANT,
        ROOM_ID,
        external_key="bulk-2",
        title="Bob Example",
        status="new",
        priority_score=76.0,
        fields={"score": 76.0, "channel": "TikTok", "fit_rating": 50, "quality_rating": 50},
        operation_action_id=action_2,
        allow_editable_fields=True,
    )
    item_missing_fields = review.upsert_item(
        TENANT,
        ROOM_ID,
        external_key="bulk-3",
        title="Carol Example",
        status="new",
        priority_score=64.0,
        fields={"score": 64.0, "channel": "YouTube"},
        suggested_fields={"fit_rating": 75, "quality_rating": 100},
    )

    alice = Actor(user_id=ALICE, role="member", tenant_id=TENANT)
    result = review.bulk_decide_items(
        alice,
        ROOM_ID,
        items=[
            {"item_id": item_ok.id, "expected_rev": 1},
            {"item_id": item_linked.id, "expected_rev": 1},
            {"item_id": item_stale.id, "expected_rev": 99},
            {"item_id": item_missing_fields.id, "expected_rev": 1},
            {"item_id": str(uuid.uuid4()), "expected_rev": 1},
        ],
        action_id="approve",
        reason="Batch verified",
    )

    assert len(result["decided"]) == 1
    assert result["decided"][0]["item_id"] == item_ok.id
    assert result["decided"][0]["item"].status == "approved"
    assert result["decided"][0]["item"].rev == 2
    assert result["decided"][0]["decision"]["action_id"] == "approve"
    # Bulk Approve must NOT authorize unseen linked operation_actions!
    assert store.action_decisions == []
    assert len(store.decisions) == 1

    assert len(result["conflicts"]) == 1
    assert result["conflicts"][0]["item_id"] == item_stale.id
    assert result["conflicts"][0]["expected_rev"] == 99
    assert result["conflicts"][0]["current_rev"] == 1

    assert len(result["errors"]) == 3
    error_ids = {e["item_id"] for e in result["errors"]}
    assert item_linked.id in error_ids
    assert item_missing_fields.id in error_ids
    assert all(e["error"] for e in result["errors"])


def test_bulk_decide_items_rejects_service_viewer_archived_and_invalid_batch_sizes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from robothor.rooms import review

    room = _review_room()
    members = {
        ALICE: RoomMember(tenant_id=TENANT, room_id=ROOM_ID, user_id=ALICE, assigned=False),
        VERA: RoomMember(tenant_id=TENANT, room_id=ROOM_ID, user_id=VERA, assigned=False),
    }
    store = _FakeReviewStore(room, members)
    _patch_review_deps(monkeypatch, store)

    item = review.upsert_item(
        TENANT,
        ROOM_ID,
        external_key="bulk-guard-1",
        title="Alice Guard",
        status="new",
        fields={"score": 80.0},
    )
    payload = [{"item_id": item.id, "expected_rev": 1}]

    # Service and agent identities are refused with RoomForbidden.
    service_actor = Actor(user_id=ALICE, role="admin", tenant_id=TENANT, is_service=True)
    with pytest.raises(RoomForbidden):
        review.bulk_decide_items(
            service_actor, ROOM_ID, items=payload, action_id="hold", reason="No agents"
        )

    # Viewer is refused with RoomForbidden.
    viewer = Actor(user_id=VERA, role="viewer", tenant_id=TENANT)
    with pytest.raises(RoomForbidden):
        review.bulk_decide_items(
            viewer, ROOM_ID, items=payload, action_id="hold", reason="Viewers read only"
        )

    # Non-member is refused with RoomNotFound.
    outsider = Actor(user_id=BOB, role="member", tenant_id=TENANT)
    with pytest.raises(RoomNotFound):
        review.bulk_decide_items(
            outsider, ROOM_ID, items=payload, action_id="hold", reason="Outsider"
        )

    # Empty list and >100 items raise ValueError.
    alice = Actor(user_id=ALICE, role="member", tenant_id=TENANT)
    with pytest.raises(ValueError, match="empty|non-empty"):
        review.bulk_decide_items(alice, ROOM_ID, items=[], action_id="hold", reason="Empty")

    too_many = [{"item_id": str(uuid.uuid4()), "expected_rev": 1} for _ in range(101)]
    with pytest.raises(ValueError, match="100"):
        review.bulk_decide_items(alice, ROOM_ID, items=too_many, action_id="hold", reason="Too big")

    # Shared reason and field_updates apply across all items in a valid batch.
    second = review.upsert_item(
        TENANT,
        ROOM_ID,
        external_key="bulk-guard-2",
        title="Bob Guard",
        status="new",
        fields={"score": 70.0},
        operation_action_id=ACTION_ID,
    )
    res = review.bulk_decide_items(
        alice,
        ROOM_ID,
        items=[
            {"item_id": item.id, "expected_rev": 1},
            {"item_id": second.id, "expected_rev": 1},
        ],
        action_id="reject",
        reason="Out of scope",
    )
    assert len(res["decided"]) == 2
    assert res["conflicts"] == []
    assert res["errors"] == []
    assert store.action_cancels == [(ACTION_ID, "Out of scope", f"member:{ALICE}")]

    # Archived room refuses bulk decisions with RoomForbidden.
    store.room = _review_room(archived_at=datetime.now(UTC))
    with pytest.raises(RoomForbidden):
        review.bulk_decide_items(
            alice,
            ROOM_ID,
            items=[{"item_id": item.id, "expected_rev": 2}],
            action_id="hold",
            reason="Archived",
        )


# ─── agent tools (no decide tool exposed!) ───────────────────────────────


def test_review_tools_registered_without_any_decide_tool() -> None:
    from robothor.engine.tools import constants, schemas
    from robothor.engine.tools.handlers import room_review

    expected_tools = {
        "room_review_upsert_item",
        "room_review_list_items",
        "room_review_get_item",
        "room_review_set_view",
    }
    assert expected_tools <= set(room_review.HANDLERS)
    assert expected_tools <= constants.ROOM_TOOLS
    all_schemas = schemas.get_engine_schemas()
    for name in expected_tools:
        assert name in all_schemas

    # Invariant: NO agent tool may take or trigger a review decision.
    for name in (*room_review.HANDLERS, *constants.ROOM_TOOLS, *all_schemas):
        assert "review_decide" not in name


def test_room_review_set_view_tool_validates_columns_and_emits_user_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from robothor.engine.tools.dispatch import ToolContext
    from robothor.engine.tools.handlers import room_review
    from robothor.rooms import review

    room = _review_room()
    members = {ALICE: RoomMember(tenant_id=TENANT, room_id=ROOM_ID, user_id=ALICE, assigned=False)}
    store = _FakeReviewStore(room, members)
    _patch_review_deps(monkeypatch, store)
    saved_views: dict[str, dict[str, Any]] = {}

    def _fake_set_suggested(
        actor, rid, *, filters=None, sort=None, search="", select_item_id=None, label=""
    ):
        schema = dict(room.settings.get("review_schema") or {})
        clean_f = review.validate_filters(filters, schema)
        clean_s = review.validate_sort(sort, schema)
        saved_views[actor.user_id] = {
            "filters": clean_f,
            "sort": clean_s,
            "search": search,
            "selectItemId": select_item_id,
            "label": label,
        }
        return saved_views[actor.user_id]

    monkeypatch.setattr(review, "save_suggested_view", _fake_set_suggested)
    monkeypatch.setattr(
        room_review,
        "_publish_view_event",
        lambda tid, rid, uid: store.events.append(
            ("agent", "room.review_view", {"room_id": rid, "tenant_id": tid, "user_id": uid})
        ),
    )

    ctx = ToolContext(agent_id="main", tenant_id=TENANT, user_id=ALICE, user_role="member")
    res = asyncio.run(
        room_review.HANDLERS["room_review_set_view"](
            {
                "room_id": ROOM_ID,
                "filters": [{"field": "score", "op": "gte", "value": 75}],
                "sort": [{"field": "score", "dir": "desc"}],
            },
            ctx,
        )
    )
    assert res["ok"] is True
    assert saved_views[ALICE]["filters"] == [{"field": "score", "op": "gte", "value": 75}]
    # SSE event carries IDs only (no filter content leaked through SSE).
    view_events = [ev for ev in store.events if ev[1] == "room.review_view"]
    assert len(view_events) == 1
    assert set(view_events[0][2].keys()) == {"room_id", "tenant_id", "user_id"}
    assert view_events[0][2]["user_id"] == ALICE

    # Unknown column is rejected cleanly.
    bad = asyncio.run(
        room_review.HANDLERS["room_review_set_view"](
            {"room_id": ROOM_ID, "filters": [{"field": "does_not_exist", "op": "eq", "value": 1}]},
            ctx,
        )
    )
    assert "error" in bad


# ─── migration 209 contract check ────────────────────────────────────────


def test_migration_209_review_lists_sql_contract() -> None:
    root = Path(__file__).resolve().parents[3]
    mig = root / "crm" / "migrations" / "209_review_lists.sql"
    manifest = (root / "robothor" / "migrations" / "manifest.txt").read_text()

    assert mig.exists(), "crm/migrations/209_review_lists.sql must exist"
    assert "crm/209_review_lists.sql" in manifest.splitlines()
    sql = mig.read_text()
    assert "'review'" in sql
    for table in ("room_review_items", "room_review_decisions", "room_review_views"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in sql
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in sql
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in sql
        assert f"CREATE POLICY tenant_isolation ON {table}" in sql
