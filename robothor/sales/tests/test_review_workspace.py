"""Unit tests for the Sales Prospect Review List workspace adapter.

Pure unit tests (no live database). Generic fixtures only.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from robothor.rooms import dal, review
from robothor.rooms.keys import room_session_key
from robothor.rooms.models import Room

TENANT = "test-tenant"
ROOM_ID = str(uuid.uuid4())
PROSPECT_ID = str(uuid.uuid4())
COMPANY_ID = str(uuid.uuid4())
PERSON_ID = str(uuid.uuid4())
ACTION_ID = str(uuid.uuid4())


def _sample_prospect(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": PROSPECT_ID,
        "company_id": COMPANY_ID,
        "name": "Acme Robotics",
        "domain": "acme.example.com",
        "source_url": "https://directory.example.com/acme",
        "status": "qualified",
        "owner": "agent",
        "operation_action_id": ACTION_ID,
        "dossier": {
            "buying_case": "industrial_automation",
            "summary": "Mid-market manufacturer expanding regional operations.",
            "services": ["Assembly", "Logistics"],
            "locations": ["Austin, TX", "Denver, CO"],
            "evidence": [
                {
                    "id": "ev-1",
                    "field": "multi_site",
                    "value": True,
                    "confidence": "supported",
                    "url": "https://acme.example.com/locations",
                    "excerpt": "Operates two regional distribution facilities.",
                },
                {
                    "id": "ev-2",
                    "field": "unsafe_check",
                    "value": True,
                    "confidence": "supported",
                    "url": "javascript:alert(1)",
                    "excerpt": "Unsafe link must be ignored.",
                },
                {
                    "id": "ev-3",
                    "field": "duplicate_url",
                    "value": True,
                    "confidence": "supported",
                    "url": "https://acme.example.com/locations",
                    "excerpt": "Duplicate URL should be deduplicated.",
                },
            ],
        },
        "qualification": {
            "policy_version": "v1",
            "buying_case": "industrial_automation",
            "score": 86,
            "decision": "qualified",
            "supported": ["multi_site", "active_hiring"],
            "missing": ["erp_stack"],
            "disproved": [],
        },
    }
    data.update(overrides)
    return data


def _sample_contacts() -> list[dict[str, Any]]:
    return [
        {
            "id": str(uuid.uuid4()),
            "person_id": PERSON_ID,
            "email": "alice@acme.example.com",
            "data": {
                "name": "Alice Smith",
                "role": "VP Operations",
                "email": "alice@acme.example.com",
                "source_url": "https://acme.example.com/team",
                "verification": "valid",
            },
        },
        {
            "name": "Bob Lee",
            "role": "Director of Supply Chain",
            "email": "bob@acme.example.com",
            "source_url": "https://acme.example.com/team",
            "verification": "unknown",
        },
    ]


def test_build_sales_review_schema_is_valid_and_complete() -> None:
    from robothor.sales.review_workspace import build_sales_review_schema

    schema = build_sales_review_schema()
    validated = review.validate_review_schema(schema)

    assert validated["item_kind"] == "sales.prospect"

    col_keys = {c["key"] for c in validated["columns"]}
    assert {"company", "industry", "fit_score", "contact_count", "stage"} <= col_keys

    statuses = {s["id"]: s for s in validated["statuses"]}
    assert set(statuses) == {"new", "approved", "hold", "rejected"}
    assert statuses["new"]["needs_decision"] is True
    assert statuses["hold"]["needs_decision"] is True
    assert statuses["approved"]["needs_decision"] is False
    assert statuses["rejected"]["needs_decision"] is False

    actions = {a["id"]: a for a in validated["actions"]}
    assert set(actions) == {"approve", "hold", "reject"}
    assert actions["approve"]["next_status"] == "approved"
    assert actions["approve"]["approves_action"] is True
    assert actions["hold"]["next_status"] == "hold"
    assert actions["hold"]["requires_reason"] is True
    assert actions["reject"]["next_status"] == "rejected"
    assert actions["reject"]["requires_reason"] is True
    assert actions["reject"]["cancels_action"] is True


def test_project_prospect_to_review_room_produces_valid_sections_and_fields() -> None:
    from robothor.sales.review_workspace import project_prospect_to_review_room

    captured: dict[str, Any] = {}

    def _fake_upsert(tenant_id: str, room_id: str, **kwargs: Any) -> dict[str, Any]:
        captured["tenant_id"] = tenant_id
        captured["room_id"] = room_id
        captured.update(kwargs)
        return {"ok": True, "external_key": kwargs["external_key"]}

    result = project_prospect_to_review_room(
        TENANT,
        ROOM_ID,
        _sample_prospect(),
        contacts=_sample_contacts(),
        upsert_fn=_fake_upsert,
    )

    assert result["ok"] is True
    assert captured["tenant_id"] == TENANT
    assert captured["room_id"] == ROOM_ID
    assert captured["title"] == "Acme Robotics"
    assert captured["status"] == "new"
    assert captured["priority_score"] == 86.0
    assert captured["crm_company_id"] == COMPANY_ID
    assert captured["crm_person_id"] == PERSON_ID
    assert captured["operation_action_id"] == ACTION_ID

    assert captured["fields"]["company"] == "Acme Robotics"
    assert captured["fields"]["industry"] == "industrial_automation"
    assert captured["fields"]["fit_score"] == 86.0
    assert captured["fields"]["contact_count"] == 2
    assert captured["fields"]["stage"] == "qualified"
    assert captured["fields"]["policy_version"] == "v1"
    assert captured["fields"]["prospect_id"]

    sections = review.validate_sections(captured["sections"])
    by_kind = {sec["kind"]: sec for sec in sections}
    assert {"metrics", "key_value", "reasons", "evidence_links"} <= set(by_kind)

    assert any(
        m["label"] == "Fit score" and m["value"] == "86" for m in by_kind["metrics"]["items"]
    )
    assert any(
        r["label"] == "Domain" and r["value"] == "acme.example.com"
        for r in by_kind["key_value"]["rows"]
    )
    assert by_kind["reasons"]["items"]

    urls = [link["url"] for link in by_kind["evidence_links"]["links"]]
    assert "https://directory.example.com/acme" in urls
    assert "https://acme.example.com/locations" in urls
    assert "https://acme.example.com/team" in urls
    assert all(url.startswith(("http://", "https://")) for url in urls)
    assert len(urls) == len(set(urls))


def test_project_prospect_status_mapping_minimal_and_validation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from robothor.sales.review_workspace import (
        apply_sales_review_decision,
        build_sales_review_schema,
        default_sales_review_views,
        project_prospect_to_review_room,
    )

    calls: list[dict[str, Any]] = []

    def _capture(_tenant: str, _room: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return kwargs

    # Real sales pipeline statuses map cleanly:
    # owner == "human_review" routes qualified/discovered prospects to "hold".
    project_prospect_to_review_room(
        TENANT,
        ROOM_ID,
        {
            "domain": "beta.example.com",
            "name": "Beta Labs",
            "status": "qualified",
            "owner": "human_review",
        },
        upsert_fn=_capture,
    )
    assert calls[-1]["status"] == "hold"
    assert calls[-1]["fields"]["contact_count"] == 0
    assert calls[-1]["fields"]["fit_score"] is None
    assert len(review.validate_sections(calls[-1]["sections"])) == 4

    for live_approved in (
        "accepted",
        "promoted",
        "engaged",
        "onboarding",
        "active",
        "awaiting_outcome_evidence",
    ):
        project_prospect_to_review_room(
            TENANT,
            ROOM_ID,
            {"id": f"p-{live_approved}", "name": "Gamma Corp", "status": live_approved},
            upsert_fn=_capture,
        )
        assert calls[-1]["status"] == "approved", live_approved

    project_prospect_to_review_room(
        TENANT,
        ROOM_ID,
        {"id": "p-3", "name": "Delta Inc", "status": "rejected"},
        upsert_fn=_capture,
    )
    assert calls[-1]["status"] == "rejected"

    # Unknown status logs a warning rather than failing silently.
    with caplog.at_level("WARNING"):
        project_prospect_to_review_room(
            TENANT,
            ROOM_ID,
            {"id": "p-unk", "name": "Mystery Co", "status": "unmapped_stage"},
            upsert_fn=_capture,
        )
    assert calls[-1]["status"] == "new"
    assert "unknown sales_prospects status" in caplog.text

    with pytest.raises(ValueError, match="id|domain"):
        project_prospect_to_review_room(TENANT, ROOM_ID, {"name": "No Key"}, upsert_fn=_capture)

    # Default views validate cleanly against the Sales schema.
    schema = build_sales_review_schema()
    views = default_sales_review_views()
    assert len(views) == 3
    for v in views:
        review.validate_filters(v["filters"], schema)
        review.validate_sort(v["sort"], schema)

    # Decision outcome sync forwards approve/reject to Sales.accept with version guards.
    accept_calls: list[tuple[Any, ...]] = []

    class _FakeSales:
        def accept(
            self,
            prospect_id,
            accepted,
            actor,
            note="",
            *,
            expected_version,
            expected_policy_version,
        ):
            accept_calls.append(
                (prospect_id, accepted, actor, note, expected_version, expected_policy_version)
            )

    item = review.ReviewItem(
        tenant_id=TENANT,
        id=str(uuid.uuid4()),
        room_id=ROOM_ID,
        external_key="prospect:p-42",
        item_kind="sales.prospect",
        title="Acme",
        fields={
            "prospect_id": "p-42",
            "prospect_version": 3,
            "policy_version": "2026-01",
        },
    )
    hold_res = apply_sales_review_decision(
        _FakeSales(), item, action_id="hold", actor="operator:alice", reason="Check later"
    )
    assert hold_res["applied"] is False
    assert accept_calls == []

    approve_res = apply_sales_review_decision(
        _FakeSales(), item, action_id="approve", actor="operator:alice", reason="Good fit"
    )
    assert approve_res == {"prospect_id": "p-42", "applied": True, "outcome": "accepted"}
    assert accept_calls == [("p-42", True, "operator:alice", "Good fit", 3, "2026-01")]


def test_project_prospect_uses_review_upsert_item_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from robothor.sales.review_workspace import (
        build_sales_review_schema,
        project_prospect_to_review_room,
    )

    room = Room(
        tenant_id=TENANT,
        id=ROOM_ID,
        kind="review",
        title="Sales prospects",
        agent_id="main",
        session_key=room_session_key("main", ROOM_ID),
        created_by=str(uuid.uuid4()),
        settings={"review_schema": build_sales_review_schema()},
    )
    saved_items: dict[str, review.ReviewItem] = {}

    monkeypatch.setattr(dal, "get_room", lambda tid, rid: room if rid == ROOM_ID else None)
    monkeypatch.setattr(review, "_validate_linked_action", lambda tid, rid, aid: None)
    monkeypatch.setattr(review, "_fetch_item_by_key", lambda tid, rid, key: None)
    monkeypatch.setattr(review, "_save_item", lambda item: saved_items.setdefault(item.id, item))
    monkeypatch.setattr(review, "_publish_event", lambda *a, **kw: None)

    item = project_prospect_to_review_room(
        TENANT,
        ROOM_ID,
        _sample_prospect(),
        contacts=_sample_contacts(),
    )
    assert isinstance(item, review.ReviewItem)
    assert item.item_kind == "sales.prospect"
    assert item.title == "Acme Robotics"
    assert item.needs_decision is True
    assert item.id in saved_items
