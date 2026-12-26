"""Operator audit trail for governed memory changes."""

from __future__ import annotations

from unittest.mock import patch

import pytest

AUDIT = "/api/audit/memory"


@pytest.mark.parametrize("fixture", ["controls_client_as_viewer", "controls_client_as_service"])
def test_non_operator_cannot_read_memory_audit(request, fixture):
    client = request.getfixturevalue(fixture)
    with patch("routers.memory_audit._fetch_page") as fetch:
        assert client.get(AUDIT).status_code == 403
    fetch.assert_not_called()


def test_operator_and_auditor_read_only_their_tenant_page(
    controls_client_as_operator, controls_client_as_auditor
):
    rows = [
        {
            "id": 9,
            "tenant_id": "default",
            "target_id": "fact-9",
            "replacement_id": None,
            "action": "correct",
            "payload": {
                "reason": "fixed",
                "text": "private raw text",
                "api_key": "sk-should-not-appear",
            },
            "recorded_at": "2026-01-03T00:00:00Z",
        },
        {
            "id": 8,
            "tenant_id": "default",
            "target_id": "fact-8",
            "replacement_id": None,
            "action": "forget",
            "payload": {"reason": "expired"},
            "recorded_at": "2026-01-02T00:00:00Z",
        },
    ]
    with patch("routers.memory_audit._fetch_page", return_value=rows) as fetch:
        response = controls_client_as_operator.get(f"{AUDIT}?limit=1&target_id=fact-9")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["count"] == 1
        assert body["next_cursor"] == "9"
        assert "private raw text" not in response.text
        assert "sk-should-not-appear" not in response.text
        assert body["events"][0]["payload"] == {"reason": "fixed"}
        assert fetch.call_args.kwargs["tenant_id"] == "default"
        assert fetch.call_args.kwargs["target_id"] == "fact-9"
        assert controls_client_as_auditor.get(AUDIT).status_code == 200


def test_child_tenant_owner_reads_only_acting_tenant(controls_client_as_other_tenant_owner):
    with patch("routers.memory_audit._fetch_page", return_value=[]) as fetch:
        response = controls_client_as_other_tenant_owner.get(AUDIT)
    assert response.status_code == 200
    assert fetch.call_args.kwargs["tenant_id"] == "acme-corp"


def test_sql_keeps_tenant_and_keyset_filters_even_with_target_id(monkeypatch):
    from unittest.mock import MagicMock

    from routers import memory_audit

    conn = MagicMock()
    conn.__enter__.return_value = conn
    cur = conn.cursor.return_value
    monkeypatch.setenv("ROBOTHOR_TENANT_ID", "acme-corp")
    cur.fetchall.return_value = []
    with patch.object(memory_audit, "get_connection", return_value=conn):
        rows = memory_audit._fetch_page(
            tenant_id="acme-corp",
            target_id="fact-9",
            action="correct",
            cursor=42,
            limit=5,
        )
    assert rows == []
    sql, params = cur.execute.call_args.args
    assert "WHERE tenant_id = %s" in sql
    assert "target_id = %s OR replacement_id = %s" in sql
    assert "id < %s" in sql
    assert "ORDER BY id DESC LIMIT %s" in sql
    assert params == ["acme-corp", "fact-9", "fact-9", "correct", 42, 6]


def test_misrouted_row_is_not_serialized_to_another_tenant(controls_client_as_operator):
    rows = [
        {
            "id": 10,
            "tenant_id": "acme-corp",
            "target_id": "secret-10",
            "replacement_id": None,
            "action": "forget",
            "payload": {"reason": "private"},
            "recorded_at": "2026-01-03T00:00:00Z",
        },
        {
            "id": 9,
            "tenant_id": "default",
            "target_id": "safe-9",
            "replacement_id": None,
            "action": "forget",
            "payload": {"reason": "expired"},
            "recorded_at": "2026-01-02T00:00:00Z",
        },
    ]
    with patch("routers.memory_audit._fetch_page", return_value=rows):
        response = controls_client_as_operator.get(AUDIT)
    assert response.status_code == 200
    assert [event["id"] for event in response.json()["events"]] == [9]
    assert "secret-10" not in response.text


@pytest.mark.parametrize(
    "query", ["limit=0", "limit=101", "limit=1_0", "cursor=0", "cursor=1_0", "cursor=-2"]
)
def test_bad_pagination_is_rejected_before_database(controls_client_as_operator, query):
    with patch("routers.memory_audit._fetch_page") as fetch:
        assert controls_client_as_operator.get(f"{AUDIT}?{query}").status_code == 422
    fetch.assert_not_called()


def test_a_service_token_cannot_read_even_an_empty_memory_page(controls_client_as_service):
    assert controls_client_as_service.get(AUDIT).status_code == 403


def test_invalid_page_is_rejected_for_an_authenticated_operator(controls_client_as_operator):
    assert controls_client_as_operator.get(AUDIT, params={"limit": 0}).status_code == 422


@pytest.mark.parametrize("checkout", [True, False])
def test_page_reads_use_only_the_host_or_checked_out_tenant(monkeypatch, checkout):
    from unittest.mock import MagicMock

    from routers import memory_audit

    from robothor.db.connection import tenant_scope
    from robothor.memory import rls_binding

    monkeypatch.setattr(rls_binding, "_rls_enabled", lambda: checkout)
    monkeypatch.setattr(rls_binding, "process_tenant", lambda: "parent" if checkout else "reader")
    conn = MagicMock()
    conn.__enter__.return_value = conn
    cur = conn.cursor.return_value
    with tenant_scope("reader"), patch.object(memory_audit, "get_connection", return_value=conn):
        memory_audit._fetch_page(
            tenant_id="reader", target_id=None, action=None, cursor=None, limit=1
        )
    calls = cur.execute.call_args_list
    if checkout:
        assert len(calls) == 1
    else:
        assert len(calls) == 2
        assert calls[0].args == ("SELECT set_config('app.tenant_id', %s, true)", ("reader",))
    assert "current_setting('app.tenant_id', true)" in calls[-1].args[0]


def test_foreign_host_tenant_cannot_be_overridden_by_a_query(monkeypatch):
    from unittest.mock import MagicMock

    from fastapi import HTTPException
    from routers import memory_audit

    from robothor.memory import rls_binding

    monkeypatch.setattr(rls_binding, "_rls_enabled", lambda: False)
    monkeypatch.setattr(rls_binding, "process_tenant", lambda: "owner")
    conn = MagicMock()
    conn.__enter__.return_value = conn
    with (
        patch.object(memory_audit, "get_connection", return_value=conn),
        pytest.raises(HTTPException) as err,
    ):
        memory_audit._fetch_page(
            tenant_id="reader", target_id=None, action=None, cursor=None, limit=1
        )
    assert err.value.status_code == 403
    conn.cursor.return_value.execute.assert_not_called()


def test_audit_projection_excludes_unstructured_values_even_under_known_keys(
    controls_client_as_operator,
):
    claim = "private travel plans"
    row = {
        "id": 11,
        "tenant_id": "default",
        "target_id": "proc:12",
        "replacement_id": claim,
        "action": "remember_rejected",
        "payload": dict.fromkeys(
            (
                "actor_id",
                "agent_id",
                "reason",
                "procedure_name",
                "source_ref",
                "visibility",
                "supporting_count",
                "at",
                "requested_authority",
            ),
            claim,
        ),
        "recorded_at": "2026-01-03T00:00:00Z",
    }
    row["payload"].update(cascade=True, effective_at="2026-01-02T10:00:00+00:00")
    with patch("routers.memory_audit._fetch_page", return_value=[row]):
        response = controls_client_as_operator.get(AUDIT)
    assert response.status_code == 200
    assert claim not in response.text
    event = response.json()["events"][0]
    assert event["replacement_id"] is None and event["target_id"] == "proc:12"
    assert event["payload"] == {"cascade": True, "effective_at": "2026-01-02T10:00:00+00:00"}


@pytest.mark.integration
@pytest.mark.parametrize("checkout", [False, True])
def test_audit_operator_page_under_app_role(
    db_conn, controls_client_as_other_tenant_owner, monkeypatch, checkout
):
    """Sibling writes share a target. Only the acting tenant and safe codes survive."""
    import uuid
    from contextlib import nullcontext

    from routers import memory_audit

    from robothor.memory import rls_binding

    marker = uuid.uuid4().hex
    with db_conn.cursor() as cur:
        for tenant in ("acme-corp", "sibling"):
            cur.execute(
                "INSERT INTO memory_orchestrator_audit(tenant_id,action,target_id,payload) "
                "VALUES (%s,'forget',%s,%s::jsonb)",
                (tenant, marker, '{"reason":"private text","cascade":true}'),
            )
        cur.execute("SET LOCAL ROLE robothor_app")
        cur.execute(
            "SELECT set_config('app.tenant_id',%s,true)", ("acme-corp" if checkout else "",)
        )
    monkeypatch.setattr(rls_binding, "_rls_enabled", lambda: checkout)
    monkeypatch.setattr(
        rls_binding, "process_tenant", lambda: "parent" if checkout else "acme-corp"
    )
    monkeypatch.setattr(memory_audit, "get_connection", lambda: nullcontext(db_conn))
    client = controls_client_as_other_tenant_owner
    res = client.get(AUDIT, params={"target_id": marker})
    assert res.status_code == 200
    assert res.json()["count"] == 1
    assert res.json()["events"][0]["payload"] == {"cascade": True}
    assert "private text" not in res.text
    if checkout:
        with db_conn.cursor() as cur:
            cur.execute("SELECT set_config('app.tenant_id','sibling',true)")
        assert client.get(AUDIT, params={"target_id": marker}).json()["events"] == []


def test_unknown_action_cannot_encode_a_private_note(controls_client_as_operator):
    marker = "private_personal_note"
    row = {
        "id": 4,
        "tenant_id": "default",
        "action": marker,
        "recorded_at": "2026-01-01T00:00:00Z",
    }
    with patch("routers.memory_audit._fetch_page", return_value=[row]):
        response = controls_client_as_operator.get(AUDIT)
    assert response.status_code == 200
    assert marker not in response.text
    assert response.json()["events"][0]["action"] == "unknown"


@pytest.mark.parametrize("parameter", ["target_id", "action"])
def test_no_filter_oracle_for_hidden_action_or_target(controls_client_as_operator, parameter):
    with patch("routers.memory_audit._fetch_page", return_value=[]) as fetch:
        response = controls_client_as_operator.get(
            AUDIT, params={parameter: "private_personal_note"}
        )
    assert response.status_code == 422
    assert "private_personal_note" not in response.text
    fetch.assert_not_called()
