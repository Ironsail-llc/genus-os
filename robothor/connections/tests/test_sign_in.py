"""Signing in to another app, and disconnecting from it."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from robothor.connections import catalog, service, store
from robothor.connections.errors import (
    AccountInactive,
    NotConnected,
    NotSetUp,
    SignInRefused,
    TemporarilyUnavailable,
    UnknownConnector,
)
from robothor.connections.store import Owner
from robothor.connections.tests.test_usable_token import connect, use

pytestmark = pytest.mark.integration

REDIRECT = "https://genus.example.com/connections/callback"


@pytest.fixture
def notes(world, fake_app, monkeypatch):
    monkeypatch.setenv("GENUS_CONNECTIONS_REDIRECT_URL", REDIRECT)
    catalog.put(world.ours, catalog.Connector.model_validate(fake_app.declaration()))
    return fake_app


def start(world, user: str = "alice", tenant: str = "ours") -> str:
    started = asyncio.run(service.start(getattr(world, tenant), getattr(world, user), "notes"))
    assert started.expires_at > datetime.now(UTC)
    return started.authorization_url


def finish(world, answer: dict[str, str], user: str = "alice", tenant: str = "ours"):
    return asyncio.run(service.finish(getattr(world, tenant), getattr(world, user), **answer))


def test_signing_in_gives_a_token_that_works(world, notes):
    label = base64.urlsafe_b64encode(json.dumps({"email": "alice@example.com"}).encode())
    notes.extra_token_fields = {"id_token": f"x.{label.decode().rstrip('=')}.x"}
    url = start(world)
    asked = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert url.startswith(f"{notes.base}/authorize?")
    assert asked["redirect_uri"] == REDIRECT
    assert asked["resource"] == notes.mcp_url
    assert asked["scope"] == "notes.read notes.write"
    assert asked["client_id"] == "genus"

    done = finish(world, notes.approve(url))
    assert (done.connector, done.state, done.label) == ("notes", "connected", "alice@example.com")
    assert done.scopes == ["notes.read", "notes.write"]
    (exchange,) = notes.token_requests("authorization_code")
    assert exchange["redirect_uri"] == REDIRECT
    assert exchange["resource"] == notes.mcp_url
    assert use(world).access_token in notes.secrets


def test_an_app_may_say_where_its_description_is_when_it_refuses(world, notes):
    notes.resource_path = "/about"
    assert finish(world, notes.approve(start(world))).state == "connected"


def test_the_app_may_grant_less_than_was_asked(world, notes):
    notes.extra_token_fields = {"scope": "notes.read"}
    assert finish(world, notes.approve(start(world))).scopes == ["notes.read"]


@pytest.mark.parametrize("token", ["garbage", "a.b.c", 7, "x.W10.x"])
def test_an_unreadable_account_name_is_left_empty(world, notes, token):
    notes.extra_token_fields = {"id_token": token}
    assert finish(world, notes.approve(start(world))).label == ""


def test_an_answer_works_once(world, notes):
    answer = notes.approve(start(world))
    finish(world, answer)
    with pytest.raises(SignInRefused):
        finish(world, answer)
    assert len(notes.token_requests("authorization_code")) == 1


def test_two_answers_at_the_same_moment_are_one(world, notes):
    answer = notes.approve(start(world))
    gate, got = threading.Barrier(2), []

    def answer_now() -> None:
        gate.wait()
        try:
            got.append(finish(world, answer).state)
        except SignInRefused:
            got.append("refused")

    both = [threading.Thread(target=answer_now) for _ in range(2)]
    for thread in both:
        thread.start()
    for thread in both:
        thread.join()
    assert sorted(got) == ["connected", "refused"]


def test_an_old_answer_is_refused(world, notes):
    answer = notes.approve(start(world))
    world.sql("UPDATE connection_sign_ins SET expires_at = now() - interval '1 second'")
    with pytest.raises(SignInRefused):
        finish(world, answer)
    assert notes.token_requests("authorization_code") == []


@pytest.mark.parametrize(("user", "tenant"), [("bob", "ours"), ("carol", "theirs")])
def test_someone_else_cannot_finish_it_and_does_not_spoil_it(world, notes, user, tenant):
    catalog.put(world.theirs, catalog.get(world.ours, "notes"))
    answer = notes.approve(start(world))
    with pytest.raises(SignInRefused):
        finish(world, answer, user, tenant)
    assert notes.token_requests("authorization_code") == []
    assert store.for_person(getattr(world, tenant), getattr(world, user)) == []
    assert finish(world, answer).state == "connected"


def test_starting_again_replaces_the_first_try(world, notes):
    first, second = start(world), start(world)
    with pytest.raises(SignInRefused):
        finish(world, notes.approve(first))
    assert finish(world, notes.approve(second)).state == "connected"


@pytest.mark.parametrize(
    "change", [{"state": "made-up"}, {"state": ""}, {"iss": "https://evil.example"}, {"code": ""}]
)
def test_a_changed_answer_is_refused(world, notes, change):
    with pytest.raises(SignInRefused):
        finish(world, {**notes.approve(start(world)), **change})
    assert notes.token_requests("authorization_code") == []


def test_a_server_that_names_itself_must_do_so(world, notes):
    notes.metadata = {"authorization_response_iss_parameter_supported": True}
    answer = notes.approve(start(world))
    del answer["iss"]
    with pytest.raises(SignInRefused):
        finish(world, answer)


def test_saying_no_is_an_answer_too(world, notes):
    answer = notes.approve(start(world))
    declined = {"state": answer["state"], "error": "access_denied"}
    with pytest.raises(SignInRefused):
        finish(world, declined)
    with pytest.raises(SignInRefused):
        finish(world, answer)
    assert store.for_person(world.ours, world.alice) == []


def test_an_entry_changed_half_way_ends_the_sign_in(world, notes):
    answer = notes.approve(start(world))
    moved = notes.declaration(mcp_url=f"{notes.base}/elsewhere")
    catalog.put(world.ours, catalog.Connector.model_validate(moved))
    with pytest.raises(SignInRefused):
        finish(world, answer)
    assert notes.token_requests("authorization_code") == []


@pytest.mark.parametrize(
    ("metadata", "resource"),
    [
        ({"issuer": "https://evil.example"}, {}),
        ({"authorization_endpoint": "https://evil.example/authorize"}, {}),
        ({"code_challenge_methods_supported": ["plain"]}, {}),
        ({}, {"resource": "https://evil.example/mcp"}),
        ({}, {"authorization_servers": ["https://evil.example"]}),
    ],
)
def test_an_app_that_does_not_match_its_entry_is_not_signed_in_to(world, notes, metadata, resource):
    notes.metadata, notes.resource_metadata = metadata, resource
    with pytest.raises(TemporarilyUnavailable):
        start(world)
    assert world.sql("SELECT 1 FROM connection_sign_ins WHERE user_id = %s", (world.alice,)) == []


def test_only_an_active_account_in_its_own_company_can_start_or_finish(world, notes):
    catalog.put(world.theirs, catalog.get(world.ours, "notes"))
    with pytest.raises(AccountInactive):
        start(world, "alice", "theirs")
    answer = notes.approve(start(world))
    world.sql("UPDATE user_accounts SET status = 'disabled' WHERE id = %s", (world.alice,))
    with pytest.raises(AccountInactive):
        start(world)
    with pytest.raises(AccountInactive):
        finish(world, answer)
    assert notes.token_requests("authorization_code") == []


@pytest.mark.parametrize("redirect", ["", "http://genus.example.com/back", "/connections"])
def test_without_a_return_address_nobody_is_sent_away(world, notes, monkeypatch, redirect):
    monkeypatch.setenv("GENUS_CONNECTIONS_REDIRECT_URL", redirect)
    with pytest.raises(NotSetUp):
        start(world)
    assert notes.requests == []


def test_without_the_vault_key_nobody_is_sent_away(world, notes, monkeypatch):
    def missing() -> bytes:
        raise FileNotFoundError("Vault master key not found at /some/path")

    monkeypatch.setattr("robothor.vault.crypto.get_master_key", missing)
    with pytest.raises(NotSetUp) as refused:
        start(world)
    assert "/some/path" not in str(refused.value)


def test_without_the_vault_key_a_person_can_still_disconnect(world, notes, monkeypatch):
    connect(world, notes, left=3600)

    def missing() -> bytes:
        raise FileNotFoundError("Vault master key not found")

    monkeypatch.setattr("robothor.vault.crypto.get_master_key", missing)
    assert asyncio.run(service.disconnect(world.ours, world.alice, "notes")) is False
    assert store.for_person(world.ours, world.alice) == []


def test_an_app_that_is_not_offered_cannot_be_started(world, notes):
    catalog.remove(world.ours, "notes")
    with pytest.raises(UnknownConnector):
        start(world)


def test_disconnecting_deletes_the_tokens_and_tells_the_app(world, notes):
    held = connect(world, notes, left=3600)
    pending = notes.approve(start(world))
    assert asyncio.run(service.disconnect(world.ours, world.alice, "notes")) is True
    assert notes.revoked == [held.refresh, held.access]
    with pytest.raises(NotConnected):
        use(world)
    with pytest.raises(SignInRefused):
        finish(world, pending)
    with pytest.raises(NotConnected):
        asyncio.run(service.disconnect(world.ours, world.alice, "notes"))


def test_disconnecting_never_waits_on_the_other_app(world, notes):
    """No revocation address, an app that is gone, or no longer offered."""
    for break_it in (
        lambda: notes.metadata.update(revocation_endpoint=None),
        lambda: catalog.put(
            world.ours,
            catalog.Connector.model_validate(
                notes.declaration(authorization_servers=["http://127.0.0.1:9"])
            ),
        ),
        lambda: catalog.remove(world.ours, "notes"),
    ):
        connect(world, notes, left=3600)
        break_it()
        assert asyncio.run(service.disconnect(world.ours, world.alice, "notes")) is False
        assert store.for_person(world.ours, world.alice) == []
    assert notes.revoked == []


def test_disconnecting_during_a_renewal_leaves_nothing_usable(world, notes):
    connect(world, notes)
    notes.may_answer.clear()

    async def disconnected_half_way() -> None:
        call = asyncio.create_task(service.usable_token(world.ours, world.alice, "notes"))
        await asyncio.to_thread(notes.token_arrived.wait, 10)
        await service.disconnect(world.ours, world.alice, "notes")
        notes.may_answer.set()
        await call

    with pytest.raises(NotConnected):
        asyncio.run(disconnected_half_way())
    assert set(notes.refreshes) <= set(notes.revoked)


def test_a_persons_list_shows_what_is_offered_and_what_is_theirs(world, notes):
    catalog.put(
        world.ours,
        catalog.Connector.model_validate(notes.declaration(id="calendar", name="Calendar")),
    )
    connect(world, notes, left=3600)

    def listed(user: str) -> dict[str, str]:
        return {c.connector: c.state for c in service.listing(world.ours, getattr(world, user))}

    assert listed("alice") == {"calendar": "not_connected", "notes": "connected"}
    assert listed("bob") == {"calendar": "not_connected", "notes": "not_connected"}
    store.lost(
        Owner(world.ours, world.alice, "notes"),
        store.for_person(world.ours, world.alice)[0].rev,
    )
    assert listed("alice")["notes"] == "needs_sign_in"
    catalog.remove(world.ours, "notes")
    assert listed("alice") == {"calendar": "not_connected", "notes": "not_offered"}


def test_nothing_written_holds_a_secret(world, notes, caplog):
    with caplog.at_level(logging.DEBUG):
        answer = notes.approve(start(world))
        finish(world, answer)
        again = notes.approve(start(world))
        notes.codes.clear()
        with pytest.raises(SignInRefused) as refused:
            finish(world, again)
        asyncio.run(service.disconnect(world.ours, world.alice, "notes"))
    verifiers = [f["code_verifier"] for f in notes.token_requests("authorization_code")]
    text = caplog.text + str(refused.value) + repr(refused.value)
    assert not [s for s in (*notes.secrets, *verifiers, answer["state"]) if s in text]
