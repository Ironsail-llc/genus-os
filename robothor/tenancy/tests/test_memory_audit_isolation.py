"""Tenant audit events never follow workload moves or unbound reads."""

import uuid

import pytest

from robothor.tenancy.move_workload import UNTOUCHED_TABLES


def test_audit_rows_stay_in_their_origin_tenant():
    assert "memory_orchestrator_audit" in UNTOUCHED_TABLES


@pytest.mark.integration
@pytest.mark.parametrize("reader", [None, "", "other", "owner"])
def test_event_table_denies_unscoped_access_even_without_a_where_clause(db_conn, reader):
    marker = uuid.uuid4().hex
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO memory_orchestrator_audit(tenant_id, action, target_id, payload) "
            "VALUES ('owner','forget',%s,'{}')",
            (marker,),
        )
        cur.execute("SET LOCAL ROLE robothor_app")
        if reader is None:
            cur.execute("RESET app.tenant_id")
        else:
            cur.execute("SELECT set_config('app.tenant_id', %s, true)", (reader,))
        cur.execute("SELECT tenant_id FROM memory_orchestrator_audit WHERE target_id=%s", (marker,))
        visible = [r[0] for r in cur.fetchall()]
        assert visible == (["owner"] if reader == "owner" else [])
