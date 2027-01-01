"""Inviting into a child tenant from the dashboard: real Postgres, RLS on.

A root operator switched into a child arms a ROOT invitation there, so the
person joins that child whatever their domain. Nobody else can: the operator's
home role is read from the database when the grant is armed, because the token
says only what was true when it was minted. An invitation that cannot work says
so in the reply, without saying which tenant, if any, claims the domain.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_local_login_child_tenant_rls_integration import (  # noqa: E402, F401, F811 - fixtures
    ISSUER,
    _bound,
    _claim,
    _sso,
    sso_env,
)
from test_sso_invitation_only_rls_integration import (  # noqa: E402, F401, F811 - fixtures
    invitation_only,
    person,
)
from test_tenant_switch_rls_integration import (  # noqa: E402, F401, F811 - pytest fixtures
    _signing_key,
    app_role,
    tenants,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.usefixtures("app_role", "sso_env", "invitation_only"),
]

ROOT = "default"


@pytest.fixture
def child(db_conn, tenants) -> str:  # noqa: F811 - the imported fixture
    """A grandchild of the platform tenant: default > parent > child a."""
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE crm_tenants SET parent_tenant_id = %s WHERE id = %s",
            (ROOT, tenants["parent"]),
        )
    return tenants["a"]


def _account(db_conn, tenant: str, role: str, *, email: str | None = None) -> str:
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO user_accounts (tenant_id, email, display_name, role, status) "
            "VALUES (%s, %s, 'Bob', %s, 'active') RETURNING id",
            (tenant, email or f"bob-{uuid.uuid4().hex[:8]}@example.com", role),
        )
        return str(cur.fetchone()[0])


def _bearer(user: str, tenant: str, role: str, *, home: str | None = None) -> dict[str, str]:
    from robothor.auth import tokens

    token = tokens.issue_access_token(user, tenant, role, home_tenant_id=home)
    return {"Authorization": f"Bearer {token}"}


async def _invite(client, headers: dict[str, str], email: str):
    return await client.post(
        "/api/users", json={"email": email, "role": "member", "sso": True}, headers=headers
    )


# ─── a root operator, switched in ────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["owner", "admin"])
@pytest.mark.parametrize("claimed_elsewhere", [False, True])
async def test_a_switched_in_root_operators_invitation_lands_in_the_child(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    child,
    person,  # noqa: F811 - the imported fixture
    monkeypatch,
    role,
    claimed_elsewhere,
):
    """Through the real switch, the real invite and the real sign-in."""
    from robothor.federation import rls_gate

    monkeypatch.setattr(rls_gate, "_rls_flag_on", lambda: True)
    monkeypatch.setattr(rls_gate, "_connection_is_superuser", lambda: False)
    email, subject = person
    if claimed_elsewhere:
        _claim(db_conn, tenants["b"], email.split("@")[1])
    operator = _account(db_conn, ROOT, role)
    switched = await test_client.post(
        "/api/auth/switch-tenant", json={"tenant": child}, headers=_bearer(operator, ROOT, role)
    )
    assert switched.status_code == 200, switched.text
    headers = {"Authorization": f"Bearer {switched.json()['access_token']}"}

    invited = await _invite(test_client, headers, email)
    assert invited.status_code == 201, invited.text
    assert "warning" not in invited.json()

    r = await _sso(test_client, email, subject)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["tenant_id"] == child
    assert _bound(db_conn, email) == [(child, "active", subject)]


@pytest.mark.asyncio
async def test_a_switched_in_root_operator_repairs_a_child_admins_invitation(
    test_client,
    db_conn,
    child,
    person,  # noqa: F811 - the imported fixture
):
    """The re-arm route, and the remedy the warning names."""
    email, subject = person
    child_admin = _account(db_conn, child, "admin")
    invited = await _invite(test_client, _bearer(child_admin, child, "admin"), email)
    assert invited.status_code == 201, invited.text
    account = invited.json()["user"]["id"]
    assert (await _sso(test_client, email, subject)).status_code == 403

    operator = _account(db_conn, ROOT, "admin")
    armed = await test_client.post(
        f"/api/users/{account}/binding-grant",
        headers=_bearer(operator, child, "admin", home=ROOT),
    )
    assert armed.status_code == 201, armed.text
    assert "warning" not in armed.json()

    r = await _sso(test_client, email, subject)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["tenant_id"] == child


# ─── nobody else arms a root invitation ──────────────────────────────────


def _child_admin(db_conn, tenants, child):  # noqa: F811
    return _bearer(_account(db_conn, child, "admin"), child, "admin")


def _middle_tenants_admin(db_conn, tenants, child):  # noqa: F811
    """Switched in from the child's parent, which is not the platform tenant."""
    parent = tenants["parent"]
    return _bearer(_account(db_conn, parent, "admin"), child, "admin", home=parent)


def _demoted_after_switching(db_conn, tenants, child):  # noqa: F811
    return _bearer(_account(db_conn, ROOT, "member"), child, "admin", home=ROOT)


def _disabled_after_switching(db_conn, tenants, child):  # noqa: F811
    """Disabled by another process while this bridge still has the account
    cached as standing."""
    from robothor.auth import session_standing

    operator = _account(db_conn, ROOT, "admin")
    assert session_standing.stands(operator, ROOT)
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_accounts SET status = 'disabled' WHERE id = %s", (operator,))
    return _bearer(operator, child, "admin", home=ROOT)


def _child_moved_out_from_under_the_root(db_conn, tenants, child):  # noqa: F811
    operator = _account(db_conn, ROOT, "admin")
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE crm_tenants SET parent_tenant_id = NULL WHERE id = %s", (tenants["parent"],)
        )
    return _bearer(operator, child, "admin", home=ROOT)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["invite", "re-arm"])
@pytest.mark.parametrize(
    "inviter",
    [
        _child_admin,
        _middle_tenants_admin,
        _demoted_after_switching,
        _disabled_after_switching,
        _child_moved_out_from_under_the_root,
    ],
)
async def test_an_invitation_that_is_not_the_roots_is_refused_at_sign_in_and_says_so(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    child,
    person,  # noqa: F811 - the imported fixture
    inviter,
    route,
):
    email, subject = person
    headers = inviter(db_conn, tenants, child)
    if route == "invite":
        made = await _invite(test_client, headers, email)
    else:
        account = _account(db_conn, child, "member", email=email)
        made = await test_client.post(f"/api/users/{account}/binding-grant", headers=headers)
    assert made.status_code == 201, made.text

    with db_conn.cursor() as cur:
        cur.execute("SELECT created_by FROM sso_binding_grants WHERE email = %s", (email,))
        assert not cur.fetchone()[0].startswith("root:")
    warning = made.json()["warning"]
    assert "will be refused" in warning
    assert "root tenant" in warning

    r = await _sso(test_client, email, subject)
    assert r.status_code == 403
    assert _bound(db_conn, email) == [(child, "active", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["member", "viewer", "auditor", "service"])
async def test_no_other_platform_identity_can_arm_an_invitation_in_a_child(
    test_client,
    db_conn,
    child,
    person,  # noqa: F811 - the imported fixture
    role,
):
    from robothor.auth import tokens

    email, _ = person
    account = _account(db_conn, child, "member", email=email)
    if role == "service":
        token = tokens.issue_access_token("agent-1", child, "service", typ="service")
        headers = {"Authorization": f"Bearer {token}"}
    else:
        headers = _bearer(_account(db_conn, ROOT, role), child, role, home=ROOT)

    assert (await _invite(test_client, headers, f"x-{email}")).status_code == 403
    armed = await test_client.post(f"/api/users/{account}/binding-grant", headers=headers)
    assert armed.status_code == 403
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM sso_binding_grants WHERE tenant_id = %s", (child,))
        assert cur.fetchone()[0] == 0


# ─── the warning ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_child_admin_is_not_warned_about_the_childs_own_domain(
    test_client,
    db_conn,
    child,
    person,  # noqa: F811 - the imported fixture
):
    email, subject = person
    _claim(db_conn, child, email.split("@")[1])
    admin = _account(db_conn, child, "admin")
    invited = await _invite(test_client, _bearer(admin, child, "admin"), email)
    assert invited.status_code == 201, invited.text
    assert "warning" not in invited.json()
    assert (await _sso(test_client, email, subject)).status_code == 200


@pytest.mark.asyncio
async def test_the_warning_is_the_same_whoever_claims_the_domain(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    child,
):
    headers = _bearer(_account(db_conn, child, "admin"), child, "admin")
    warnings = set()
    for claimed_by in (None, ROOT, tenants["b"]):
        domain = f"case-{uuid.uuid4().hex[:8]}.example"
        if claimed_by:
            _claim(db_conn, claimed_by, domain)
        invited = await _invite(test_client, headers, f"alice@{domain}")
        assert invited.status_code == 201, invited.text
        warnings.add(invited.json()["warning"])
    assert len(warnings) == 1
    warning = warnings.pop()
    assert not any(tenant in warning for tenant in tenants.values())


@pytest.mark.asyncio
async def test_an_invitation_without_sso_carries_no_sign_in_warning(
    test_client,
    db_conn,
    child,
    person,  # noqa: F811 - the imported fixture
):
    admin = _account(db_conn, child, "admin")
    invited = await test_client.post(
        "/api/users",
        json={"email": person[0], "role": "member"},
        headers=_bearer(admin, child, "admin"),
    )
    assert invited.status_code == 201, invited.text
    assert "warning" not in invited.json()


# ─── a root invitation that cannot work ──────────────────────────────────


def _runbook_delete(tenant: str, email: str) -> str:
    """The SQL the runbook prints, so what is tested is what an operator runs."""
    runbook = Path(__file__).resolve().parents[3] / "docs/runbooks/TENANT_HIERARCHY.md"
    section = runbook.read_text(encoding="utf-8").split("**One person, two accounts.**", 1)[1]
    sql = section.split("```sql\n", 1)[1].split("```", 1)[0]
    assert sql.startswith("DELETE FROM user_accounts")
    assert "'acme-child-a'" in sql and "'alice@example.com'" in sql
    return sql.replace("acme-child-a", tenant).replace("alice@example.com", email)


def _root_operator(db_conn, tenant: str) -> dict[str, str]:
    """A root admin, acting in ``tenant`` (or at home, when it is the root)."""
    return _bearer(_account(db_conn, ROOT, "admin"), tenant, "admin", home=ROOT)


def _bind(db_conn, account: str, subject: str) -> None:
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE user_accounts SET idp_issuer = %s, idp_subject = %s WHERE id = %s",
            (ISSUER, subject, account),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("where", "bound"),
    [(ROOT, True), (ROOT, False), ("b", True)],
    ids=["routed-bound", "routed-unbound", "elsewhere-bound"],
)
async def test_a_root_invite_says_the_person_has_an_account_elsewhere_and_the_remedy_works(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    child,
    person,  # noqa: F811 - the imported fixture
    where,
    bound,
):
    """Refused before anything is written: a second account here would be dead,
    and would itself make ``move-account`` refuse."""
    from robothor.auth import accounts

    email, subject = person
    other = tenants.get(where, where)
    existing = _account(db_conn, other, "member", email=email)
    if bound:
        _bind(db_conn, existing, subject)
    headers = _root_operator(db_conn, child)

    invited = await _invite(test_client, headers, email)
    assert invited.status_code == 409, invited.text
    detail = invited.json()["detail"]
    assert other in detail
    assert f"genus tenant move-account --email {email} --to {child}" in detail
    assert [row[0] for row in _bound(db_conn, email)] == [other]

    accounts.move_account(existing, child, actor="cli:test")
    if not bound:
        armed = await test_client.post(f"/api/users/{existing}/binding-grant", headers=headers)
        assert armed.status_code == 201, armed.text
        assert "warning" not in armed.json()
    r = await _sso(test_client, email, subject)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["tenant_id"] == child


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", [True, False])
async def test_a_root_re_arm_says_the_person_has_an_account_elsewhere(
    test_client,
    db_conn,
    child,
    person,  # noqa: F811 - the imported fixture
    bound,
):
    email, subject = person
    existing = _account(db_conn, ROOT, "member", email=email)
    if bound:
        _bind(db_conn, existing, subject)
    here = _account(db_conn, child, "member", email=email)

    armed = await test_client.post(
        f"/api/users/{here}/binding-grant", headers=_root_operator(db_conn, child)
    )
    assert armed.status_code == 201, armed.text
    warning = armed.json()["warning"]
    assert ROOT in warning
    assert "TENANT_HIERARCHY.md" in warning

    r = await _sso(test_client, email, subject)
    assert r.status_code == (200 if bound else 403)
    if bound:
        assert r.json()["user"]["tenant_id"] == ROOT

    # The runbook's way out ("One person, two accounts"): delete the account
    # never used here, then move the other one in.
    with db_conn.cursor() as cur:
        cur.execute(_runbook_delete(child, email))
        assert cur.rowcount == 1
    from robothor.auth import accounts

    assert accounts.move_account(existing, child, actor="cli:test").to_tenant == child


@pytest.mark.parametrize(
    "used",
    ["channel", "telegram", "telegram by contact", "channel by contact", "revoked channel"],
)
def test_the_runbook_never_deletes_an_account_used_through_a_channel(
    db_conn,
    child,
    person,  # noqa: F811 - the imported fixture
    used,
):
    """Someone who only ever wrote on a channel has no password, no identity
    binding and no sign-in time, and is still a person using that account."""
    email, _ = person
    account = _account(db_conn, child, "member", email=email)
    contact = str(uuid.uuid4())
    native = str(uuid.uuid4().int % 10**12)
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO crm_people (id, first_name, last_name, tenant_id) "
            "VALUES (%s, 'Bob', 'Example', %s)",
            (contact, child),
        )
        cur.execute("UPDATE user_accounts SET person_id = %s WHERE id = %s", (contact, account))
        member = account
        if "contact" in used:
            # As `genus user add` writes it: its own user id, the same contact.
            member = str(uuid.uuid4())
        if used != "channel" and used != "revoked channel":
            cur.execute(
                "INSERT INTO tenant_users (user_id, person_id, telegram_user_id, display_name, "
                "tenant_id, role) VALUES (%s, %s, %s, 'Bob', %s, 'member')",
                (
                    member,
                    contact if "contact" in used else None,
                    native if "telegram" in used else None,
                    child,
                ),
            )
        if "channel" in used:
            cur.execute(
                "INSERT INTO user_channel_identities (tenant_id, user_id, channel, native_id, "
                "paired_by, revoked_at) VALUES (%s, %s, 'slack', %s, 'cli:test', "
                "CASE WHEN %s THEN NOW() END)",
                (child, member, native, used == "revoked channel"),
            )
        cur.execute(_runbook_delete(child, email))
        # A revoked pairing no longer lets anyone in, so it does not count.
        assert cur.rowcount == (1 if used == "revoked channel" else 0)


@pytest.mark.asyncio
async def test_a_second_root_invitation_names_the_first_and_revoking_it_works(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    child,
    person,  # noqa: F811 - the imported fixture
):
    from argparse import Namespace

    from robothor.cli.auth import cmd_auth

    email, subject = person
    sibling = tenants["b"]
    first = await _invite(test_client, _root_operator(db_conn, sibling), email)
    assert first.status_code == 201, first.text
    assert "warning" not in first.json()

    second = await _invite(test_client, _root_operator(db_conn, child), email)
    assert second.status_code == 201, second.text
    warning = second.json()["warning"]
    assert f"genus auth grants --tenant {sibling}" in warning
    assert "genus auth revoke-binding" in warning
    assert (await _sso(test_client, email, subject)).status_code == 403

    revoked = cmd_auth(
        Namespace(
            auth_command="revoke-binding", grant_id=first.json()["grant"]["id"], tenant=sibling
        )
    )
    assert revoked == 0
    r = await _sso(test_client, email, subject)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["tenant_id"] == child


@pytest.mark.asyncio
@pytest.mark.parametrize("earlier", ["expired", "a child admin's", "another issuer's", "unbound"])
async def test_a_root_invitation_that_will_work_carries_no_warning(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    child,
    person,  # noqa: F811 - the imported fixture
    earlier,
):
    """What is in another tenant, but does not stand in the way."""
    email, subject = person
    _account(db_conn, tenants["b"], "member", email=email)
    if earlier != "unbound":
        creator = "operator:x" if earlier == "a child admin's" else "root:operator:x"
        issuer = "https://other-idp.example.com" if earlier == "another issuer's" else None
        age = "-1 hour" if earlier == "expired" else "1 hour"
        with db_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO sso_binding_grants (tenant_id, email, created_by, issuer, "
                "expires_at) VALUES (%s, %s, %s, %s, NOW() + %s::interval)",
                (tenants["b"], email, creator, issuer, age),
            )
    invited = await _invite(test_client, _root_operator(db_conn, child), email)
    assert invited.status_code == 201, invited.text
    assert "warning" not in invited.json()
    r = await _sso(test_client, email, subject)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["tenant_id"] == child


@pytest.mark.asyncio
async def test_a_child_admin_learns_nothing_about_an_account_elsewhere(
    test_client,
    db_conn,
    child,
):
    headers = _bearer(_account(db_conn, child, "admin"), child, "admin")
    answers = []
    for known in (False, True):
        email = f"alice@case-{uuid.uuid4().hex[:8]}.example"
        if known:
            _account(db_conn, ROOT, "member", email=email)
        invited = await _invite(test_client, headers, email)
        answers.append((invited.status_code, invited.json()["warning"]))
    assert answers[0] == answers[1]
