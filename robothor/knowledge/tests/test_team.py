"""Versioned team teaching stays tenant-scoped and out of private recall."""

from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest

from robothor.knowledge import team

pytestmark = pytest.mark.integration


@pytest.fixture
def tenant(db_conn, monkeypatch):
    name = f"test-team-{uuid.uuid4().hex}"
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Test team')", (name,))

    @contextmanager
    def connection():
        yield db_conn

    monkeypatch.setattr(team, "get_connection", connection)
    return name


def call(tenant: str, action: str, **params):
    return team.team_knowledge(tenant_id=tenant, actor="staff-1", action=action, params=params)


def test_create_compare_and_swap_history_and_restore(tenant):
    created = call(
        tenant,
        "create",
        title="Office hours",
        body="Doors close at six.",
        staff_only=False,
        reason="Initial instruction",
    )
    assert created["status"] == 201
    first = created["body"]["item"]
    assert first["kind"] == "taught" and first["version"] == 1
    assert first["updated_by"] == "staff-1"
    assert first["source"] == "knowledge_page" and not first["removed"]
    assert first["updated_at"]

    stale = call(
        tenant,
        "update",
        id=first["id"],
        expected_version=2,
        title="Office hours",
        body="Doors close at seven.",
        staff_only=False,
        reason="New schedule",
    )
    assert stale["status"] == 409
    assert call(tenant, "read", id=first["id"])["body"]["item"]["version"] == 1

    changed = call(
        tenant,
        "update",
        id=first["id"],
        expected_version=1,
        title="Office hours",
        body="Doors close at seven.",
        staff_only=False,
        reason="New schedule",
    )["body"]["item"]
    assert changed["version"] == 2 and changed["body"] == "Doors close at seven."
    removed = call(tenant, "remove", id=first["id"], expected_version=2, reason="Seasonal closure")[
        "body"
    ]["item"]
    assert removed["removed"] and removed["version"] == 3
    assert call(tenant, "list")["body"]["items"] == []
    assert (
        call(
            tenant,
            "restore",
            id=first["id"],
            expected_version=2,
            version=1,
            reason="Stale return",
        )["status"]
        == 409
    )

    restored = call(
        tenant,
        "restore",
        id=first["id"],
        expected_version=3,
        version=1,
        reason="Return to original hours",
    )["body"]["item"]
    assert restored["version"] == 4 and restored["body"] == "Doors close at six."
    assert not restored["removed"]
    versions = call(tenant, "history", id=first["id"])["body"]["versions"]
    assert [row["version"] for row in versions] == [4, 3, 2, 1]
    assert [row["reason"] for row in versions] == [
        "Return to original hours",
        "Seasonal closure",
        "New schedule",
        "Initial instruction",
    ]


def test_list_filter_cursor_and_private_search_boundary(tenant):
    entries = []
    for title, body, private in (
        ("Schedule", "Open on Monday.", False),
        ("Staff routing", "Internal instruction only.", True),
        ("Schedule notes", "Open on Tuesday.", False),
    ):
        entries.append(
            call(
                tenant,
                "create",
                title=title,
                body=body,
                staff_only=private,
                reason="Team instruction",
            )["body"]["item"]
        )
    page = call(tenant, "list", q="Schedule", limit=1)["body"]
    assert len(page["items"]) == 1 and page["next_cursor"]
    next_page = call(tenant, "list", q="Schedule", limit=1, cursor=page["next_cursor"])["body"]
    assert len(next_page["items"]) == 1
    assert page["items"][0]["id"] != next_page["items"][0]["id"]
    assert "excerpt" in page["items"][0] and "body" not in page["items"][0]
    found = team.search_team_knowledge(tenant_id=tenant, query="instruction", limit=50)
    assert found == []
    found = team.search_team_knowledge(tenant_id=tenant, query="Open", limit=50)
    assert {row["id"] for row in found} == {entries[0]["id"], entries[2]["id"]}
    assert all(set(row) == {"id", "version", "title", "body"} for row in found)


def test_unknown_tenant_and_actor_are_refused(tenant):
    assert (
        team.team_knowledge(
            tenant_id="test-nonexistent", actor="staff-1", action="list", params={}
        )["status"]
        == 403
    )
    assert (
        team.team_knowledge(
            tenant_id=tenant,
            actor="",
            action="create",
            params={"title": "T", "body": "B", "staff_only": False, "reason": "R"},
        )["status"]
        == 403
    )
    assert (
        call(
            tenant,
            "create",
            title="T",
            body="B",
            staff_only=False,
            reason="R",
            source=[],
        )["status"]
        == 422
    )


def test_benchmark_cannot_publish_teaching(tenant, monkeypatch):
    monkeypatch.setattr(
        "robothor.engine.run_context.benchmark_write_refused", lambda *_a, **_k: True
    )
    assert (
        call(
            tenant,
            "create",
            title="Training",
            body="Only for staff.",
            staff_only=True,
            reason="Draft",
        )["status"]
        == 403
    )
    assert call(tenant, "list")["body"]["items"] == []


def test_question_can_match_a_complete_title_but_not_a_single_unrelated_word(tenant):
    current = call(
        tenant,
        "create",
        title="Project review",
        body="Hold the meeting on Friday.",
        staff_only=False,
        reason="Change day",
    )["body"]["item"]
    # A newly edited, broader reference should not beat the exact title.
    call(
        tenant,
        "create",
        title="Other meeting notes",
        body="Bring the project review notes to Monday's daily check.",
        staff_only=False,
        reason="Checklist",
    )
    rows = team.search_team_knowledge(
        tenant_id=tenant, query="When does our project review happen?", limit=1
    )
    assert [r["id"] for r in rows] == [current["id"]]
    assert team.search_team_knowledge(tenant_id=tenant, query="Project travel limits") == []
    assert team.search_team_knowledge(tenant_id=tenant, query="the and is") == []


def test_withdrawn_text_leaves_search_and_returns_on_restore(tenant):
    """Removing an article immediately drops it from search_team_knowledge; restoring brings it back."""
    created = call(
        tenant,
        "create",
        title="Shipping cutoffs",
        body="Same-day dispatch closes at 2pm Eastern.",
        staff_only=False,
        reason="Policy",
    )["body"]["item"]
    assert [
        r["id"]
        for r in team.search_team_knowledge(tenant_id=tenant, query="Shipping cutoffs", limit=3)
    ] == [created["id"]]

    removed = call(
        tenant,
        "remove",
        id=created["id"],
        expected_version=1,
        reason="Temporary pause",
    )
    assert removed["status"] == 200
    assert team.search_team_knowledge(tenant_id=tenant, query="Shipping cutoffs", limit=3) == []

    restored = call(
        tenant,
        "restore",
        id=created["id"],
        expected_version=2,
        version=1,
        reason="Resumed",
    )
    assert restored["status"] == 200
    assert [
        r["id"]
        for r in team.search_team_knowledge(tenant_id=tenant, query="Shipping cutoffs", limit=3)
    ] == [created["id"]]


def test_second_tenant_cannot_read_edit_remove_restore_or_view_history(tenant, db_conn):
    """Every store operation isolates rows by tenant_id and answers 404 across tenants."""
    other = f"test-other-{uuid.uuid4().hex}"
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Other')", (other,))

    created = call(
        tenant,
        "create",
        title="Escalation path",
        body="Route urgent billing issues to tier two.",
        staff_only=False,
        reason="Initial",
    )["body"]["item"]
    eid = created["id"]

    assert call(other, "read", id=eid)["status"] == 404
    assert call(other, "history", id=eid)["status"] == 404
    assert (
        call(
            other,
            "update",
            id=eid,
            expected_version=1,
            title="Hijacked",
            body="Nope",
            staff_only=False,
            reason="Unauthorized",
        )["status"]
        == 404
    )
    assert call(other, "remove", id=eid, expected_version=1, reason="Unauthorized")["status"] == 404
    assert (
        call(
            other,
            "restore",
            id=eid,
            expected_version=1,
            version=1,
            reason="Unauthorized",
        )["status"]
        == 404
    )
    assert team.search_team_knowledge(tenant_id=other, query="Escalation path", limit=3) == []


def test_entry_survives_commit_and_pool_restart(db_conn):
    """Committed team knowledge persists across pool close/restart on a fresh connection."""
    from robothor.db.connection import close_pool, get_connection

    name = f"test-restart-{uuid.uuid4().hex}"
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO crm_tenants (id, display_name) VALUES (%s, 'Restart')", (name,)
            )
    try:
        created = team.team_knowledge(
            tenant_id=name,
            actor="staff-1",
            action="create",
            params={
                "title": "Restart survival",
                "body": "Persisted across pool reconnect.",
                "staff_only": False,
                "reason": "Durability check",
            },
        )
        assert created["status"] == 201
        entry_id = created["body"]["item"]["id"]

        close_pool()

        after = team.team_knowledge(
            tenant_id=name, actor="staff-1", action="read", params={"id": entry_id}
        )
        assert after["status"] == 200
        assert after["body"]["item"]["body"] == "Persisted across pool reconnect."
        hits = team.search_team_knowledge(tenant_id=name, query="Restart survival", limit=3)
        assert [h["id"] for h in hits] == [entry_id]
    finally:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM team_knowledge_items WHERE tenant_id = %s", (name,))
                cur.execute("DELETE FROM crm_tenants WHERE id = %s", (name,))


def test_check_tracks_the_saved_version_across_edit_removal_and_restore(tenant, monkeypatch):
    from robothor.engine import services
    from robothor.engine.tools.handlers.memory import _with_team_guidance

    monkeypatch.setattr(services, "get_service", lambda key: team.team_knowledge)
    monkeypatch.setattr(team, "_embed_text", lambda *args, **kwargs: None)
    terms = "Workshop closing checklist"

    def check(version: int | None, wording: str = "") -> None:
        preview = call(tenant, "preview", query=terms)
        assert preview["status"] == 200
        saved = _with_team_guidance(tenant, {"query": terms}, [])
        if version is None:
            assert preview["body"] == {"match": None, "suggestions": [], "related_only": False}
            assert saved == []
        else:
            assert preview["body"]["match"] == {"title": terms, "version": version, "fits": True}
            assert len(saved) == 1 and saved[0]["version"] == version
            assert wording in saved[0]["fact_text"]

    entry = call(
        tenant, "create", title=terms, body="Lock the cabinet.", reason="Opening", staff_only=False
    )["body"]["item"]["id"]
    check(1, "Lock the cabinet.")
    call(
        tenant,
        "update",
        id=entry,
        expected_version=1,
        title=terms,
        body="Lock both cabinets.",
        reason="Second cabinet",
        staff_only=False,
    )
    check(2, "Lock both cabinets.")
    call(tenant, "remove", id=entry, expected_version=2, reason="Move out")
    check(None)
    call(tenant, "restore", id=entry, expected_version=3, version=1, reason="Return")
    check(4, "Lock the cabinet.")
