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


def test_sql_keeps_tenant_and_keyset_filters_even_with_target_id():
    from unittest.mock import MagicMock

    from routers import memory_audit

    conn = MagicMock()
    conn.__enter__.return_value = conn
    cur = conn.cursor.return_value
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
