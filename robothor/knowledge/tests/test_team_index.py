"""Real-store checks for the bounded shared Knowledge vector repair."""

from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest

from robothor.knowledge import team, team_index

pytestmark = pytest.mark.integration


@pytest.fixture
def store(db_conn, monkeypatch):
    @contextmanager
    def connection():
        yield db_conn

    monkeypatch.setattr(team, "get_connection", connection)
    monkeypatch.setattr(team_index, "get_connection", connection, raising=False)
    monkeypatch.setattr(team, "_embed_text", lambda *_a, **_k: None)
    tenant = f"test-index-{uuid.uuid4().hex}"
    other = f"test-index-{uuid.uuid4().hex}"
    inactive = f"test-index-{uuid.uuid4().hex}"
    with db_conn.cursor() as cur:
        for name, active in ((tenant, True), (other, True), (inactive, False)):
            cur.execute(
                "INSERT INTO crm_tenants (id, display_name, active) VALUES (%s, %s, %s)",
                (name, "Fictional team", active),
            )
    return tenant, other, inactive


def _row(conn, tenant, title, *, staff_only=False, removed=False):
    entry_id = str(uuid.uuid4())
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO team_knowledge_items "
            "(tenant_id, id, version, title, body, staff_only, removed, updated_by, source) "
            "VALUES (%s, %s, 1, %s, %s, %s, %s, 'staff', 'knowledge_page')",
            (tenant, entry_id, title, f"Body for {title}.", staff_only, removed),
        )
    return entry_id


def _vector(conn, tenant, entry_id):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT embedding IS NOT NULL, version, title, body FROM team_knowledge_items "
            "WHERE tenant_id = %s AND id = %s",
            (tenant, entry_id),
        )
        return cur.fetchone()


@pytest.mark.asyncio
async def test_repairs_only_current_shared_active_tenant(store, db_conn, monkeypatch):
    tenant, other, inactive = store
    good = _row(db_conn, tenant, "Packing checklist")
    private = _row(db_conn, tenant, "Private notes", staff_only=True)
    removed = _row(db_conn, tenant, "Old notes", removed=True)
    indexed = _row(db_conn, tenant, "Already indexed")
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE team_knowledge_items SET embedding = %s::vector WHERE id = %s",
            ("[" + ",".join(["0.2"] * 1024) + "]", indexed),
        )
    foreign = _row(db_conn, other, "Other team")
    disabled = _row(db_conn, inactive, "Disabled team")
    seen = []
    connection_open = False
    original_connection = team_index.get_connection

    @contextmanager
    def tracked_connection():
        nonlocal connection_open
        connection_open = True
        try:
            with original_connection() as conn:
                yield conn
        finally:
            connection_open = False

    def embedding(text):
        assert not connection_open
        seen.append(text)
        return [0.1] * 1024

    monkeypatch.setattr(team_index, "get_connection", tracked_connection)
    monkeypatch.setattr(team_index, "_embed_text", embedding, raising=False)
    assert await team_index.repair_missing_team_vectors(tenant) == 1
    assert seen == ["Packing checklist\n\nBody for Packing checklist."]
    assert _vector(db_conn, tenant, good)[0]
    assert _vector(db_conn, tenant, indexed)[0]
    for scope, entry in (
        (tenant, private),
        (tenant, removed),
        (other, foreign),
        (inactive, disabled),
    ):
        assert not _vector(db_conn, scope, entry)[0]
    assert await team_index.repair_missing_team_vectors(inactive) == 0


@pytest.mark.asyncio
async def test_restore_during_embedding_does_not_write_old_vector(store, db_conn, monkeypatch):
    tenant = store[0]
    entry_id = _row(db_conn, tenant, "First title")
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO team_knowledge_versions "
            "(tenant_id, item_id, version, title, body, staff_only, removed, updated_by, "
            "updated_at, source, reason) "
            "SELECT tenant_id, id, version, title, body, staff_only, removed, updated_by, "
            "updated_at, source, 'Initial' FROM team_knowledge_items WHERE id = %s",
            (entry_id,),
        )
        cur.execute(
            "UPDATE team_knowledge_items SET version = 2, title = 'Second title', "
            "body = 'Second body' WHERE id = %s",
            (entry_id,),
        )
    seen = []

    def embedding(text):
        seen.append(text)
        if len(seen) == 1:
            result = team.team_knowledge(
                tenant_id=tenant,
                actor="staff",
                action="restore",
                params={"id": entry_id, "expected_version": 2, "version": 1, "reason": "Restore"},
            )
            assert result["status"] == 200
        return [0.1] * 1024

    monkeypatch.setattr(team_index, "_embed_text", embedding, raising=False)
    assert await team_index.repair_missing_team_vectors(tenant) == 0
    assert _vector(db_conn, tenant, entry_id)[:2] == (False, 3)
    assert await team_index.repair_missing_team_vectors(tenant) == 1
    assert _vector(db_conn, tenant, entry_id)[0]
    assert seen == ["Second title\n\nSecond body", "First title\n\nBody for First title."]


@pytest.mark.asyncio
async def test_failures_rotate_past_first_batch(store, db_conn, monkeypatch):
    tenant = store[0]
    for i in range(5):
        _row(db_conn, tenant, f"Item {i}")
    seen = []

    def embedding(text):
        seen.append(text)
        return [0.1] * 1024 if len(seen) == 3 else None

    monkeypatch.setattr(team_index, "_embed_text", embedding, raising=False)
    assert await team_index.repair_missing_team_vectors(tenant) == 0
    assert len(seen) == 2
    assert await team_index.repair_missing_team_vectors(tenant) == 1
    assert len(seen) == 4


@pytest.mark.asyncio
async def test_empty_and_replaced_provider_are_quiet(store, db_conn, monkeypatch):
    tenant = store[0]
    assert await team_index.repair_missing_team_vectors(tenant) == 0
    entry_id = _row(db_conn, tenant, "Provider article")
    monkeypatch.setattr("robothor.engine.services.get_service", lambda _name: object())
    monkeypatch.setattr(team_index, "get_connection", lambda: pytest.fail("core scanned"))
    assert await team_index.repair_missing_team_vectors(tenant) == 0
    assert not _vector(db_conn, tenant, entry_id)[0]
