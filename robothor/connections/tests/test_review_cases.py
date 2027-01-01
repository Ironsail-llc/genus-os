"""Races and changed settings that once slipped past the other tests."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from robothor.connections import catalog, oauth, service, store
from robothor.connections.errors import (
    AccountInactive,
    AppSetupProblem,
    SignInRefused,
    SignInRequired,
    TemporarilyUnavailable,
)
from robothor.connections.store import Owner
from robothor.connections.tests.test_sign_in import REDIRECT, finish, start
from robothor.connections.tests.test_usable_token import connect, state, use

pytestmark = pytest.mark.integration


@pytest.fixture
def notes(world, fake_app, monkeypatch):
    monkeypatch.setenv("GENUS_CONNECTIONS_REDIRECT_URL", REDIRECT)
    catalog.put(world.ours, catalog.Connector.model_validate(fake_app.declaration()))
    return fake_app


def change(world, app, **to: Any) -> None:
    catalog.put(world.ours, catalog.Connector.model_validate(app.declaration(**to)))


def held_by_alice(world) -> store.Tokens:
    alice = Owner(world.ours, world.alice, "notes")
    return store.open_tokens(alice, store.load(alice))


@pytest.mark.parametrize("answer", [None, (400, {"error": "invalid_grant"})])
def test_an_old_renewal_does_not_touch_a_newer_sign_in(world, notes, answer):
    connect(world, notes)
    notes.token_answer = answer
    notes.may_answer.clear()

    async def reconnected_half_way() -> store.Tokens:
        call = asyncio.create_task(service.usable_token(world.ours, world.alice, "notes"))
        assert await asyncio.to_thread(notes.token_arrived.wait, 10)
        await service.disconnect(world.ours, world.alice, "notes")
        await asyncio.to_thread(connect, world, notes, left=3600)
        # Signed in once more, so that counting from 1 reaches the old claim.
        newest = await asyncio.to_thread(connect, world, notes, left=3600)
        notes.may_answer.set()
        await asyncio.gather(call, return_exceptions=True)
        return newest

    newest = asyncio.run(reconnected_half_way())
    assert state(world) == ("connected", True)
    assert held_by_alice(world) == newest


def test_a_trailing_slash_on_the_sign_in_server_changes_nothing(world, notes):
    held = connect(world, notes, left=3600)
    change(world, notes, authorization_servers=[f"{notes.base}/"])
    assert use(world).access_token == held.access


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ((400, {"error": "unauthorized_client"}), AppSetupProblem),
        ((400, {"error": "token_gone"}), TemporarilyUnavailable),
        ((200, {"error": "token_gone"}), TemporarilyUnavailable),
    ],
)
def test_an_unclear_refusal_keeps_the_sign_in_and_offers_a_new_one(world, notes, answer, error):
    connect(world, notes)
    notes.token_answer = answer
    with pytest.raises(error) as refused:
        use(world)
    assert "or sign in to it again" in refused.value.message
    assert "token_gone" not in refused.value.message
    assert state(world) == ("connected", True)


def test_an_app_that_sends_no_new_refresh_token_keeps_the_old_one(world, notes):
    held = connect(world, notes)
    notes.give_refresh = False
    got = use(world)
    now = held_by_alice(world)
    assert got.access_token == now.access != held.access
    assert now.refresh == held.refresh


def test_a_claim_that_has_passed_saves_and_drops_nothing(world, notes):
    held = connect(world, notes, left=3600)
    alice = Owner(world.ours, world.alice, "notes")
    passed = store.load(alice).rev - 1
    other = replace(held, access="access-other", refresh="refresh-other")
    assert store.renewed(alice, passed, other, scopes=None, expires_at=None) is False
    store.lost(alice, passed)
    assert state(world) == ("connected", True)
    assert held_by_alice(world) == held


#: The client or the sign-in server is another; every address may still be called.
def changes(app) -> list[dict[str, Any]]:
    return [
        {"client_id": "another"},
        {"authorization_servers": ["https://login.example.com"], "other_origins": [app.base]},
    ]


@pytest.mark.parametrize("which", [0, 1])
def test_a_connection_of_another_client_or_server_is_not_used(world, notes, which):
    connect(world, notes, left=3600)
    change(world, notes, **changes(notes)[which])
    with pytest.raises(SignInRequired):
        use(world)
    assert state(world) == ("needs_sign_in", False)
    assert notes.requests == []


@pytest.mark.parametrize(("which", "error"), [(0, SignInRefused), (1, TemporarilyUnavailable)])
def test_a_sign_in_is_not_finished_with_another_client_or_server(world, notes, which, error):
    answer = notes.approve(start(world))
    change(world, notes, **changes(notes)[which])
    with pytest.raises(error):
        finish(world, answer)
    assert notes.token_requests("authorization_code") == []
    assert store.for_person(world.ours, world.alice) == []


@pytest.mark.parametrize("which", [0, 1])
def test_disconnecting_sends_nothing_to_another_client_or_server(world, notes, which):
    connect(world, notes, left=3600)
    change(world, notes, **changes(notes)[which])
    assert asyncio.run(service.disconnect(world.ours, world.alice, "notes")) is False
    assert notes.requests == []
    assert store.for_person(world.ours, world.alice) == []


def test_no_answer_before_the_token_was_sent_can_be_retried_at_once(world, notes):
    connect(world, notes)
    notes.metadata = {"padding": "x" * (oauth.MAX_ANSWER_BYTES + 1)}
    with pytest.raises(TemporarilyUnavailable):
        use(world)
    assert notes.token_requests("refresh_token") == []
    notes.metadata = {}
    assert use(world).access_token in notes.secrets


def test_disabling_the_account_during_the_exchange_leaves_no_sign_in(world, notes):
    answer = notes.approve(start(world))
    notes.may_answer.clear()

    async def disabled_half_way() -> None:
        call = asyncio.create_task(service.finish(world.ours, world.alice, **answer))
        assert await asyncio.to_thread(notes.token_arrived.wait, 10)
        world.sql("UPDATE user_accounts SET status = 'disabled' WHERE id = %s", (world.alice,))
        notes.may_answer.set()
        await call

    with pytest.raises(AccountInactive):
        asyncio.run(disabled_half_way())
    assert world.sql("SELECT 1 FROM user_connections WHERE user_id = %s", (world.alice,)) == []
    given = {s for s in notes.secrets if s.startswith(("access-", "refresh-"))}
    assert len(given) == 2
    assert set(notes.revoked) == given
