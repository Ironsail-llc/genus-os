"""Races and changed settings that once slipped past the other tests."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from robothor.connections import catalog, service, store
from robothor.connections.errors import AppSetupProblem, TemporarilyUnavailable
from robothor.connections.store import Owner
from robothor.connections.tests.test_sign_in import REDIRECT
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
