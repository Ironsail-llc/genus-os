"""A disabled account is nobody on any channel, against the real schema.

Disabling somebody on the Users page changes ``user_accounts.status`` alone:
their Telegram row and their channel bindings stay. The webchat resolver always
refused such an account; these are the other two, which join it.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from robothor.engine import users
from robothor.identity import resolve_identity, resolvers

pytestmark = pytest.mark.integration


class People:
    """One tenant's people, by the rows each way of knowing them writes."""

    def __init__(self, cur: Any, tenant: str) -> None:
        self.cur, self.tenant = cur, tenant

    def person(self) -> str:
        person = str(uuid.uuid4())
        self.cur.execute(
            "INSERT INTO crm_people (id, first_name, tenant_id) VALUES (%s, 'Alice', %s)",
            (person, self.tenant),
        )
        return person

    def account(self, status: str, person: str | None = None) -> str:
        self.cur.execute(
            "INSERT INTO user_accounts (tenant_id, email, display_name, status, person_id) "
            "VALUES (%s, %s, 'Alice', %s, %s) RETURNING id::TEXT AS id",
            (self.tenant, f"{uuid.uuid4().hex[:8]}@example.com", status, person),
        )
        return str(self.cur.fetchone()["id"])

    def telegram(self, person: str | None = None, user: str = "") -> tuple[str, str]:
        """``(telegram id, tenant_users.user_id)``."""
        native, user = str(uuid.uuid4().int)[:12], user or str(uuid.uuid4())
        self.cur.execute(
            "INSERT INTO tenant_users (telegram_user_id, user_id, display_name, tenant_id, "
            "role, person_id) VALUES (%s, %s, 'Alice', %s, 'user', %s)",
            (native, user, self.tenant, person),
        )
        return native, user

    def paired(self, channel: str, user: str) -> str:
        native = f"U{uuid.uuid4().hex[:8]}"
        self.cur.execute(
            "INSERT INTO user_channel_identities (tenant_id, user_id, channel, native_id, "
            "paired_by) VALUES (%s, %s, %s, %s, 'cli:test')",
            (self.tenant, user, channel, native),
        )
        return native

    def known(self, channel: str, native: str) -> Any:
        return resolve_identity(channel, native, self.tenant, fresh=True)


@pytest.fixture
def people(db_cursor: Any, mock_get_connection: Any) -> Any:
    tenant = f"test-{uuid.uuid4().hex[:8]}"
    db_cursor.execute(
        "INSERT INTO crm_tenants (id, display_name) VALUES (%s, %s)", (tenant, tenant)
    )
    users.clear_cache()
    resolvers.clear_cache()
    yield People(db_cursor, tenant)
    users.clear_cache()
    resolvers.clear_cache()


#: Slack, and a plugin's channel: both resolve out of ``user_channel_identities``.
CHANNELS = ["slack", "example-channel"]


def test_a_disabled_account_is_nobody_on_telegram(people):
    person = people.person()
    people.account("disabled", person)
    native, _ = people.telegram(person)
    assert people.known("telegram", native) is None


def test_nor_on_telegram_when_the_row_names_the_account_itself(people):
    """Approving a Telegram pairing by email writes the account's id, and no person."""
    native, _ = people.telegram(user=people.account("disabled"))
    assert people.known("telegram", native) is None
    in_use = people.account("active")
    native, _ = people.telegram(user=in_use)
    assert people.known("telegram", native).user_account_id == in_use


@pytest.mark.parametrize("channel", CHANNELS)
def test_a_disabled_account_is_nobody_on_a_paired_channel(people, channel):
    native = people.paired(channel, people.account("disabled"))
    assert people.known(channel, native) is None


@pytest.mark.parametrize("channel", CHANNELS)
def test_nor_through_a_pairing_that_names_their_telegram_user(people, channel):
    """A pairing may name ``tenant_users.user_id``; the account is its person's."""
    person = people.person()
    people.account("disabled", person)
    _, user = people.telegram(person)
    assert people.known(channel, people.paired(channel, user)) is None


@pytest.mark.parametrize("status", ["active", "invited"])
def test_an_account_that_is_not_disabled_is_known_as_before(people, status):
    """``genus user add`` leaves it ``invited`` until the first sign-in."""
    person = people.person()
    account = people.account(status, person)
    native, user = people.telegram(person)
    assert people.known("telegram", native).user_account_id == account
    for channel in CHANNELS:
        assert people.known(channel, people.paired(channel, account)).user_account_id == account
        assert people.known(channel, people.paired(channel, user)).tenant_user_id == user


def test_somebody_without_an_account_is_known_as_before(people):
    native, user = people.telegram(people.person())
    unlinked, _ = people.telegram()
    assert people.known("telegram", native).tenant_user_id == user
    assert people.known("telegram", unlinked) is not None
    for channel in CHANNELS:
        assert people.known(channel, people.paired(channel, user)) is not None
        assert people.known(channel, people.paired(channel, "nobody-has-a-row")) is not None


def test_a_person_with_another_account_in_use_is_known_by_that_one(people):
    person = people.person()
    people.account("disabled", person)
    in_use = people.account("active", person)
    people.account("disabled", person)
    native, user = people.telegram(person)
    assert people.known("telegram", native).user_account_id == in_use
    assert people.known("slack", people.paired("slack", user)) is not None
