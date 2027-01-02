"""SSO by invitation only: real Postgres, RLS on, as ``robothor_app``.

With ``GENUS_SSO_INVITATION_ONLY`` on, a verified SSO sign-in never creates an
account. The person joins through a live binding grant, in the tenant that
invited them, or is refused with one answer that is the same whatever the
reason, so a refusal says nothing about which addresses are known.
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
    _child_admin_grant,
    _claim,
    _cli_sso_invite,
    _seed_passwordless,
    _sso,
    sso_env,
)
from test_tenant_switch_rls_integration import (  # noqa: E402, F401, F811 - pytest fixtures
    _AppRoleConn,
    _signing_key,
    app_role,
    tenants,  # noqa: F811 - the imported fixture
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("app_role", "sso_env")]

REFUSED = {"error": "account not eligible for SSO", "code": "invitation_required"}


@pytest.fixture
def invitation_only(monkeypatch, _signing_key):  # noqa: F811 - the imported fixture
    from robothor.settings import reset_settings

    monkeypatch.setenv("GENUS_SSO_INVITATION_ONLY", "true")
    reset_settings()


@pytest.fixture
def person() -> tuple[str, str]:
    """An address nobody knows, on a domain nobody claims, and its IdP subject."""
    sfx = uuid.uuid4().hex[:8]
    return f"alice@unclaimed-{sfx}.example", f"sub-{sfx}"


def _expire(db_conn, email: str) -> None:
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE sso_binding_grants SET expires_at = NOW() - interval '1 minute' "
            "WHERE email = %s",
            (email,),
        )


def _revoke(db_conn, email: str) -> None:
    with db_conn.cursor() as cur:
        cur.execute("UPDATE sso_binding_grants SET revoked_at = NOW() WHERE email = %s", (email,))


def _spend(db_conn, email: str) -> None:
    with db_conn.cursor() as cur:
        cur.execute("UPDATE sso_binding_grants SET used_at = NOW() WHERE email = %s", (email,))


def _pin_elsewhere(db_conn, email: str) -> None:
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE sso_binding_grants SET issuer = 'https://other-idp.example.com' "
            "WHERE email = %s",
            (email,),
        )


# ─── the default is unchanged ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_by_default_a_first_sign_in_still_creates_the_account(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    person,
):
    email, subject = person
    r = await _sso(test_client, email, subject)
    assert r.status_code == 200, r.text
    assert _bound(db_conn, email) == [("default", "active", subject)]


@pytest.mark.asyncio
async def test_by_default_a_refusal_carries_no_invitation_code(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    person,
):
    email, subject = person
    _seed_passwordless(db_conn, "default", email)
    r = await _sso(test_client, email, subject)
    assert r.status_code == 403
    assert r.json() == {"error": "account not eligible for SSO"}


# ─── nobody joins uninvited ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_uninvited_person_is_refused_and_nothing_is_created(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    invitation_only,
    person,
):
    email, subject = person
    r = await _sso(test_client, email, subject)
    assert r.status_code == 403
    assert r.json() == REFUSED
    assert _bound(db_conn, email) == []


@pytest.mark.asyncio
async def test_a_claimed_domain_does_not_let_an_uninvited_person_in(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    invitation_only,
    person,
):
    email, subject = person
    _claim(db_conn, tenants["a"], email.split("@")[1])
    r = await _sso(test_client, email, subject)
    assert r.status_code == 403
    assert _bound(db_conn, email) == []


@pytest.mark.asyncio
async def test_every_refusal_gives_the_same_answer(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    invitation_only,
):
    """Whether the address is unknown, invited too long ago, or already has an
    account somewhere: one status, one body, and no row written."""

    def unknown(email: str) -> None:
        return None

    def invited_then(change):
        def prepare(email: str) -> None:
            _cli_sso_invite(tenants["a"], email)
            change(db_conn, email)

        return prepare

    def never_granted(email: str) -> None:
        _seed_passwordless(db_conn, tenants["a"], email)

    def bound_to_someone_else(email: str) -> None:
        _cli_sso_invite(tenants["a"], email)
        _spend(db_conn, email)
        with db_conn.cursor() as cur:
            cur.execute(
                "UPDATE user_accounts SET idp_issuer = %s, idp_subject = %s WHERE email = %s",
                (ISSUER, f"other-{uuid.uuid4().hex}", email),
            )

    def disabled_after_binding(email: str) -> None:
        _seed_passwordless(db_conn, tenants["a"], email)
        with db_conn.cursor() as cur:
            cur.execute(
                "UPDATE user_accounts SET idp_issuer = %s, idp_subject = %s, "
                "status = 'disabled' WHERE email = %s",
                (ISSUER, f"sub-{email}", email),
            )

    cases = {
        "unknown": unknown,
        "expired": invited_then(_expire),
        "revoked": invited_then(_revoke),
        "used": invited_then(_spend),
        "wrong issuer": invited_then(_pin_elsewhere),
        "account without an invitation": never_granted,
        "bound to another identity": bound_to_someone_else,
        "disabled": disabled_after_binding,
    }
    answers = {}
    for name, prepare in cases.items():
        email = f"alice@case-{uuid.uuid4().hex[:8]}.example"
        prepare(email)
        before = _bound(db_conn, email)
        r = await _sso(test_client, email, f"sub-{email}")
        answers[name] = (r.status_code, r.json())
        assert _bound(db_conn, email) == before, name
    assert answers == dict.fromkeys(cases, (403, REFUSED))


# ─── an invitation puts the person in the inviting tenant ────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("claimed_by", [None, "b"])
async def test_a_root_invitation_signs_in_to_its_tenant_whatever_the_domain(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    invitation_only,
    person,
    claimed_by,
):
    email, subject = person
    if claimed_by:
        _claim(db_conn, tenants[claimed_by], email.split("@")[1])
    _cli_sso_invite(tenants["a"], email)
    r = await _sso(test_client, email, subject)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["tenant_id"] == tenants["a"]
    assert _bound(db_conn, email) == [(tenants["a"], "active", subject)]


@pytest.mark.asyncio
async def test_someone_already_bound_signs_in_as_before(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    invitation_only,
    person,
):
    email, subject = person
    _cli_sso_invite(tenants["a"], email)
    first = await _sso(test_client, email, subject)
    again = await _sso(test_client, email, subject)
    assert first.status_code == again.status_code == 200, again.text
    assert again.json()["user"]["id"] == first.json()["user"]["id"]


@pytest.mark.asyncio
async def test_a_child_admins_dashboard_invitation_works_for_a_domain_the_child_claims(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    invitation_only,
    person,
):
    """Through the real invite route, as the child's own admin."""
    from robothor.auth import tokens

    email, subject = person
    _claim(db_conn, tenants["a"], email.split("@")[1])
    admin = _seed_passwordless(db_conn, tenants["a"], f"bob-{subject}@example.com")
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_accounts SET role = 'admin' WHERE id = %s", (admin,))
    token = tokens.issue_access_token(admin, tenants["a"], "admin")
    invited = await test_client.post(
        "/api/users",
        json={"email": email, "role": "member", "sso": True},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert invited.status_code == 201, invited.text

    r = await _sso(test_client, email, subject)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["tenant_id"] == tenants["a"]


# ─── a child admin's invitation cannot take someone else's sign-in ───────


@pytest.mark.asyncio
async def test_a_child_admins_invitation_is_refused_when_the_address_is_not_the_childs(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    invitation_only,
    person,
):
    """One tenant invited the address and no account exists elsewhere, and it is
    still refused: binding is permanent and platform-wide, so the first child
    to type an address would own that person's sign-in from then on."""
    email, subject = person
    _child_admin_grant(db_conn, tenants["a"], email)
    r = await _sso(test_client, email, subject)
    assert r.status_code == 403
    assert r.json() == REFUSED
    assert _bound(db_conn, email) == [(tenants["a"], "active", None)]


@pytest.mark.asyncio
async def test_a_child_admins_earlier_invitation_does_not_take_or_block_the_root_one(
    test_client,
    db_conn,
    tenants,  # noqa: F811 - the imported fixture
    invitation_only,
    person,
):
    """The case that decides the rule above. Child a invites the address, the
    person tries, and only then does the operator invite them to child b."""
    email, subject = person
    _child_admin_grant(db_conn, tenants["a"], email)
    early = await _sso(test_client, email, subject)
    assert early.status_code == 403

    _cli_sso_invite(tenants["b"], email)
    r = await _sso(test_client, email, subject)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["tenant_id"] == tenants["b"]


# ─── the refusal is audited, without the address ─────────────────────────


@pytest.fixture
def audit_in_this_test(db_conn):
    """Audit rows go through this test's own connection: the audit logger's
    pool outlives a test, so a later test would read a rolled-back one."""
    from robothor.audit import logger

    logger.set_connection_factory(lambda: _AppRoleConn(db_conn))
    yield
    logger.reset_connection_factory()


@pytest.mark.asyncio
async def test_a_refusal_is_audited_for_the_platform_tenant_without_the_address(
    test_client,
    db_conn,
    audit_in_this_test,
    tenants,  # noqa: F811 - the imported fixture
    invitation_only,
    person,
):
    email, subject = person
    domain = email.split("@")[1]
    _claim(db_conn, tenants["a"], domain)
    await _sso(test_client, email, subject)
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT tenant_id, status, details, audit_log::text FROM audit_log "
            "WHERE event_type = 'auth.sso.refused' AND details->>'routed_tenant' = %s",
            (tenants["a"],),
        )
        rows = cur.fetchall()
    assert len(rows) == 1
    tenant_id, status, details, whole_row = rows[0]
    # The platform tenant's trail: a child admin reading why a sign-in was
    # refused could tell a known address from an unknown one.
    assert (tenant_id, status) == ("default", "denied")
    assert details["reason"] == "not_invited"
    for private in (email, domain, subject, "Alice"):
        assert private not in whole_row
