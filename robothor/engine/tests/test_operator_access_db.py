"""The access rule's own queries, against the real schema.

``test_operator_access.py`` decides every case over fake rows, which would also
answer a query naming a column that does not exist. These run the same
functions on a migrated database.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from robothor.engine import operator_access, session_registry, users
from robothor.engine.models import TriggerType
from robothor.engine.session import AgentSession
from robothor.engine.tests.test_operator_access import own_chat
from robothor.engine.tools.dispatch import ToolContext, run_execute_kwargs
from robothor.identity import resolve_identity, resolvers

pytestmark = pytest.mark.integration


@pytest.fixture
def tenant(db_cursor: Any, mock_get_connection: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    name = f"test-{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("ROBOTHOR_TENANT_ID", name)
    db_cursor.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, %s)", (name, name))
    users.clear_cache()
    resolvers.clear_cache()
    yield name
    users.clear_cache()
    resolvers.clear_cache()


def _account(cur: Any, tenant: str, name: str, role: str = "admin", person: str | None = None):
    cur.execute(
        "INSERT INTO user_accounts (tenant_id, email, display_name, role, person_id) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id::TEXT AS id",
        (tenant, f"{uuid.uuid4().hex[:8]}@example.com", name, role, person),
    )
    return cur.fetchone()["id"]


def _telegram_user(cur: Any, tenant: str, name: str, person: str | None = None) -> tuple[str, str]:
    native, user = str(uuid.uuid4().int)[:12], f"tu-{uuid.uuid4().hex[:8]}"
    cur.execute(
        "INSERT INTO tenant_users (telegram_user_id, user_id, display_name, tenant_id, role, "
        "person_id) VALUES (%s, %s, %s, %s, 'admin', %s)",
        (native, user, name, tenant, person),
    )
    return native, user


@pytest.fixture
def ask(tenant: str) -> Any:
    """The answer of :func:`operator_access.refusal` for a message on a channel."""
    live: list[AgentSession] = []

    def _ask(channel: str, native: str, trigger: TriggerType) -> ToolContext:
        session = AgentSession("main", trigger, own_chat(trigger, native), tenant_id=tenant)
        session.identity = resolve_identity(channel, native, tenant)
        assert session.identity is not None
        session.run.user_id = native
        session.run.user_role = session.identity.role
        session_registry.register(session)
        live.append(session)
        config = SimpleNamespace(id="main", task_author_override="")
        kwargs = run_execute_kwargs(session, config, workspace="", timeout=5)
        kwargs.pop("timeout")
        return ToolContext(**kwargs)

    yield _ask
    for session in live:
        session_registry.unregister(session)


@pytest.mark.parametrize("change", ["role = 'member'", "status = 'disabled'"])
def test_the_account_of_an_admin_is_read_again_on_both_chats(db_cursor, tenant, ask, change):
    person = str(uuid.uuid4())
    db_cursor.execute(
        "INSERT INTO crm_people (id, first_name, tenant_id) VALUES (%s, 'Alice', %s)",
        (person, tenant),
    )
    account = _account(db_cursor, tenant, "Alice", person=person)
    native, _user = _telegram_user(db_cursor, tenant, "Alice", person)
    calls = [
        ask("webchat", account, TriggerType.WEBCHAT),
        ask("telegram", native, TriggerType.TELEGRAM),
    ]
    assert [operator_access.refusal(ctx) for ctx in calls] == [None, None]
    assert [operator_access.actor(ctx) for ctx in calls] == [account, account]

    db_cursor.execute(f"UPDATE user_accounts SET {change} WHERE id = %s", (account,))

    assert all(operator_access.refusal(ctx) for ctx in calls)


def test_a_history_gets_the_names_of_accounts_and_of_telegram_users(db_cursor, tenant):
    alice = _account(db_cursor, tenant, "Alice")
    unnamed = _account(db_cursor, tenant, "", role="member")
    _native, carol = _telegram_user(db_cursor, tenant, "Carol")
    db_cursor.execute("SELECT email::TEXT AS email FROM user_accounts WHERE id = %s", (unnamed,))
    email = db_cursor.fetchone()["email"]

    rows = [{"actor": actor} for actor in (alice, unnamed, carol, "someone-removed", "")]

    named = [row["actor"] for row in operator_access.named(rows)]
    assert named == ["Alice", email, "Carol", "someone-removed", ""]
