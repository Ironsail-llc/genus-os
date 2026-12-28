"""The restricted application role must use the mail actor's tenant."""

from uuid import uuid4

import pytest

from robothor.db.connection import effective_tenant, tenant_scope
from robothor.engine.tools.handlers import gws
from tests.rls_app_role import app_role, rls_tenants  # noqa: F401 - pytest fixtures

pytestmark = pytest.mark.integration


def test_mail_opt_out_and_recipient_follow_actor(db_conn, app_role, rls_tenants, monkeypatch):  # noqa: F811
    """One address, different people and opposite preferences in two tenants."""
    allowed, blocked = rls_tenants["a"], rls_tenants["b"]
    addr = f"{uuid4().hex}@example.com"
    message_id = uuid4().hex
    person = str(uuid4())
    with db_conn.cursor() as cur:
        for owner, pid in ((allowed, person), (blocked, str(uuid4()))):
            cur.execute(
                "INSERT INTO crm_people (id, tenant_id, first_name, email, do_not_contact) "
                "VALUES (%s, %s, 'Test', %s, %s)",
                (pid, owner, addr, owner == blocked),
            )

    monkeypatch.setattr(gws, "_dnc_mode", lambda: "enforce")
    with tenant_scope(allowed):
        refusal = gws._dnc_refusal("gws_gmail_reply", addr, tenant_id=blocked)
        assert refusal and refusal["guard"] == "do_not_contact" and addr in refusal["error"]
        assert effective_tenant() == allowed

    with tenant_scope(blocked):
        assert gws._dnc_refusal("gws_gmail_send", addr, tenant_id=allowed) is None
        gws._record_sent_email(
            result={"id": message_id},
            to=addr,
            cc="",
            subject="Test",
            body="Test",
            tenant_id=allowed,
        )
        assert effective_tenant() == blocked

    with db_conn.cursor() as cur:
        cur.execute(
            """
            SELECT t.tenant_id, m.tenant_id, p.tenant_id, p.person_id::text,
                   a.tenant_id, a.person_id::text
            FROM message m
            JOIN message_thread t ON t.id = m.thread_id
            JOIN message_participant p ON p.message_id = m.id
            JOIN timeline_activity a ON a.source_table = 'message' AND a.source_id = m.id::text
            WHERE m.external_message_id = %s
            """,
            (message_id,),
        )
        assert cur.fetchall() == [(allowed, allowed, allowed, person, allowed, person)]
