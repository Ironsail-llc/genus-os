"""An owner who switched in from the company above, with row-level security on.

Their account lives in the parent, where a connection bound to the company they
act in does not see it. ``test_operator_access.py`` cannot show that: every
connection sees its fake rows. Here the accounts are real rows, read as the
engine of one company reads them, through a role that cannot pass the policy
(``tests/rls_app_role.py``).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from robothor.engine import operator_access, users
from robothor.engine.tests.test_operator_access import call  # noqa: F401 - fixture
from robothor.engine.tests.test_operator_access_db import _account
from robothor.engine.tests.test_operator_instructions import workspace  # noqa: F401 - fixture
from robothor.engine.tests.test_operator_instructions_tools import _page
from robothor.engine.tools.dispatch import builtin_handlers
from robothor.identity import IdentityContext, resolve_identity, resolvers
from tests.rls_app_role import app_role, rls_tenants  # noqa: F401 - fixtures

pytestmark = pytest.mark.integration

AGENT = "example-agent"


@pytest.fixture
def companies(rls_tenants, db_cursor) -> dict[str, str]:  # noqa: F811
    """``root`` with the children ``a`` and ``b``, and two more below ``a``."""
    ids = dict(rls_tenants)
    for name, parent in (("under_a", "a"), ("lowest", "under_a")):
        ids[name] = f"{ids['a']}-{name}"
        db_cursor.execute(
            "INSERT INTO crm_tenants (id, display_name, parent_tenant_id) VALUES (%s, %s, %s)",
            (ids[name], name, ids[parent]),
        )
    return ids


@pytest.fixture
def engine(app_role, companies, call, monkeypatch) -> Any:  # noqa: F811
    """``engine(company)`` binds this process to one company, as its engine is,
    and answers a function that gives the call of a person signed in there."""

    def _engine(company: str) -> Any:
        here = companies[company]
        monkeypatch.setenv("ROBOTHOR_TENANT_ID", here)

        def _signed_in(account: str) -> Any:
            person = resolve_identity("webchat", account, here)
            assert person is not None, "the engine does not know who is signed in"
            return call(person, tenant_id=here)

        return _signed_in

    users.clear_cache()
    resolvers.clear_cache()
    yield _engine
    users.clear_cache()
    resolvers.clear_cache()


@pytest.mark.parametrize("role", ["owner", "admin"])
@pytest.mark.parametrize("company", ["a", "under_a", "lowest"])
def test_the_parents_owner_or_admin_is_accepted_in_a_company_below(
    db_cursor, companies, engine, role, company
):
    alice = _account(db_cursor, companies["root"], "Alice", role)

    ctx = engine(company)(alice)

    assert ctx.identity.acting is True
    assert operator_access.refusal(ctx) is None
    assert operator_access.actor(ctx) == alice


@pytest.mark.parametrize("change", ["role = 'member'", "status = 'disabled'"])
def test_their_standing_in_the_parent_is_read_again(db_cursor, companies, engine, change):
    alice = _account(db_cursor, companies["root"], "Alice", "owner")
    ctx = engine("a")(alice)
    assert operator_access.refusal(ctx) is None

    db_cursor.execute(f"UPDATE user_accounts SET {change} WHERE id = %s", (alice,))

    assert operator_access.refusal(ctx)


@pytest.mark.parametrize(
    ("home", "fields", "here"),
    [
        pytest.param("root", {"role": "member"}, "a", id="a member of the parent"),
        pytest.param("root", {"status": "disabled"}, "a", id="a disabled owner of the parent"),
        pytest.param("b", {}, "a", id="the owner of a sibling"),
        pytest.param("b", {}, "under_a", id="the owner of the parent's sibling"),
        pytest.param("a", {}, "root", id="the owner of a child, in the parent"),
        pytest.param("lowest", {}, "a", id="the owner of a company further down"),
    ],
)
def test_nobody_else_is_known_or_accepted(db_cursor, companies, engine, call, home, fields, here):  # noqa: F811
    account = _account(db_cursor, companies[home], "Alice", fields.get("role", "owner"))
    db_cursor.execute(
        "UPDATE user_accounts SET status = %s WHERE id = %s",
        (fields.get("status", "active"), account),
    )
    engine(here)
    tenant = companies[here]

    assert resolve_identity("webchat", account, tenant) is None
    # Nor when the run says otherwise, as one that began before the change would.
    said = IdentityContext(tenant, "webchat", account, verified=True, role="owner", acting=True)
    assert operator_access.refusal(call(said, tenant_id=tenant))


def test_their_correction_is_saved_and_shown_under_their_name(
    db_cursor,
    companies,
    engine,
    workspace,  # noqa: F811
    monkeypatch,
):
    writer = SimpleNamespace(submit=lambda *_args, **_kwargs: None)
    monkeypatch.setattr("robothor.engine.event_writer.get_event_writer", lambda: writer)
    signed_in = engine("a")
    alice = signed_in(_account(db_cursor, companies["root"], "Alice", "owner"))
    bob = signed_in(_account(db_cursor, companies["a"], "Bob", "admin"))

    def use(ctx: Any, tool: str, **args: Any) -> dict[str, Any]:
        answer: dict[str, Any] = asyncio.run(
            builtin_handlers()[tool]({"agent_id": AGENT, **args}, ctx)
        )
        assert "error" not in answer, answer
        return answer

    for ctx, text in ((bob, "First."), (alice, "Second.")):
        stamp = use(ctx, "read_agent_instructions")["read_stamp"]
        use(ctx, "update_agent_instructions", text=text, reason="Wrong.", read_stamp=stamp)

    read = use(bob, "read_agent_instructions")
    assert (read["text"], read["saved_by"]) == ("Second.", "Alice")
    assert read["earlier_versions"][0]["saved_by"] == "Bob"
    assert [row["actor"] for row in _page("/history")["history"]][:2] == ["Alice", "Bob"]
