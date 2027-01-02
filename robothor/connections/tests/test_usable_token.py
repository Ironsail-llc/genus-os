"""Getting a token to use: one renewal at a time, and no way to lose one quietly."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from robothor.connections import catalog, oauth, service, store
from robothor.connections.errors import (
    AccountInactive,
    NotConnected,
    SignInRequired,
    TemporarilyUnavailable,
    UnknownConnector,
)
from robothor.connections.store import Owner, Tokens
from robothor.connections.tests.support import MASTER_KEY

pytestmark = pytest.mark.integration


@pytest.fixture
def notes(world, fake_app):
    catalog.put(world.ours, catalog.Connector.model_validate(fake_app.declaration()))
    return fake_app


def connect(world, app, *, left: int = -60, refresh: bool = True) -> Tokens:
    """Alice is signed in; her access token ends ``left`` seconds from now."""
    access, token = app.sign_in()
    held = Tokens(
        access=access,
        refresh=token if refresh else None,
        mcp_url=app.mcp_url,
        resource=app.mcp_url,
        issuer=app.base,
        client_id="genus",
    )
    store.save(
        Owner(world.ours, world.alice, "notes"),
        held,
        label="alice@example.com",
        scopes=["notes.read"],
        expires_at=datetime.now(UTC) + timedelta(seconds=left),
    )
    return held


def use(world, **kw):
    return asyncio.run(service.usable_token(world.ours, world.alice, "notes", **kw))


def state(world) -> tuple[str, bool]:
    ((found, sealed),) = world.sql(
        "SELECT state, sealed_tokens IS NOT NULL FROM user_connections WHERE user_id = %s",
        (world.alice,),
    )
    return found, sealed


def lapse(world) -> None:
    """The process that claimed the renewal has been gone for an hour."""
    world.sql("UPDATE user_connections SET refresh_started_at = now() - interval '1 hour'")


def test_a_live_token_is_used_as_it_is(world, notes):
    held = connect(world, notes, left=3600)
    got = use(world)
    assert (got.access_token, got.mcp_url) == (held.access, notes.mcp_url)
    assert notes.requests == []
    assert held.access not in repr(got)


def test_an_ended_token_is_renewed_and_the_new_pair_is_kept(world, notes):
    held = connect(world, notes)
    first = use(world)
    assert first.access_token != held.access
    assert use(world).access_token == first.access_token
    world.sql("UPDATE user_connections SET expires_at = now() - interval '1 minute'")
    assert use(world).access_token not in (held.access, first.access_token)
    assert [f["refresh_token"] for f in notes.token_requests("refresh_token")][0] == held.refresh
    assert len(notes.token_requests("refresh_token")) == 2


def test_many_callers_at_once_make_one_renewal(world, notes):
    connect(world, notes)
    gate = threading.Barrier(8)

    def call(_: int) -> str:
        gate.wait()
        return use(world).access_token

    with ThreadPoolExecutor(8) as pool:
        got = set(pool.map(call, range(8)))
    assert len(got) == 1
    assert len(notes.token_requests("refresh_token")) == 1


def test_separate_processes_make_one_renewal(world, notes, tmp_path):
    connect(world, notes)
    key = tmp_path / "key"
    key.write_bytes(MASTER_KEY)
    dsn = dict(part.split("=", 1) for part in world.dsn.split())
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST")} | {
        "GENUS_VAULT_KEY_FILE": str(key),
        "ROBOTHOR_RLS_ENABLED": "1",
        "ROBOTHOR_DB_NAME": dsn["dbname"],
        "ROBOTHOR_DB_USER": dsn["user"],
        "ROBOTHOR_DB_PASSWORD": dsn.get("password", ""),
        "ROBOTHOR_DB_HOST": dsn.get("host", ""),
        "ROBOTHOR_DB_PORT": dsn.get("port", "5432"),
    }
    code = (
        "import asyncio, sys; from robothor.connections.service import usable_token; "
        "print('ready', flush=True); sys.stdin.readline(); "
        "print(asyncio.run(usable_token(*sys.argv[1:])).access_token)"
    )
    running = [
        subprocess.Popen(
            [sys.executable, "-c", code, world.ours, world.alice, "notes"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        for _ in range(3)
    ]
    for process in running:
        assert process.stdout.readline().strip() == "ready"
    for process in running:
        process.stdin.write("go\n")
        process.stdin.flush()
    answers = [process.communicate(timeout=60) for process in running]
    assert {process.returncode for process in running} == {0}, answers
    assert len({out for out, _ in answers}) == 1
    assert len(notes.token_requests("refresh_token")) == 1


def test_a_refused_renewal_asks_the_person_to_sign_in_again(world, notes):
    connect(world, notes)
    notes.refreshes.clear()
    with pytest.raises(SignInRequired):
        use(world)
    assert state(world) == ("needs_sign_in", False)
    asked = len(notes.requests)
    with pytest.raises(SignInRequired):
        use(world)
    assert len(notes.requests) == asked


def test_dying_between_the_answer_and_the_save_ends_in_signing_in_again(world, notes, monkeypatch):
    """The app has replaced the refresh token and nobody has the new one."""
    held = connect(world, notes)
    alice = Owner(world.ours, world.alice, "notes")
    assert store.claim(alice, store.load(alice).rev)
    asyncio.run(oauth.refresh(catalog.get(world.ours, "notes"), held))

    # Until that process must be dead, nobody touches the spent token.
    monkeypatch.setattr(service, "WAIT_SECONDS", 0.3)
    with pytest.raises(TemporarilyUnavailable):
        use(world)
    assert len(notes.token_requests("refresh_token")) == 1

    lapse(world)
    with pytest.raises(SignInRequired):
        use(world)
    assert state(world) == ("needs_sign_in", False)


def test_dying_before_the_request_loses_nothing(world, notes):
    connect(world, notes)
    alice = Owner(world.ours, world.alice, "notes")
    store.claim(alice, store.load(alice).rev)
    lapse(world)
    assert use(world).access_token


def test_a_caller_that_gives_up_does_not_lose_the_new_pair(world, notes):
    connect(world, notes)
    notes.may_answer.clear()

    async def stopped_half_way() -> str:
        call = asyncio.create_task(service.usable_token(world.ours, world.alice, "notes"))
        await asyncio.to_thread(notes.token_arrived.wait, 10)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        notes.may_answer.set()
        return (await service.usable_token(world.ours, world.alice, "notes")).access_token

    assert asyncio.run(stopped_half_way()) in notes.secrets
    assert len(notes.token_requests("refresh_token")) == 1


def test_a_failed_save_is_tried_again(world, notes, monkeypatch):
    connect(world, notes)
    real, tries = store.renewed, []

    def flaky(*args, **kw):
        tries.append(1)
        if len(tries) < 3:
            raise ConnectionError("database away")
        return real(*args, **kw)

    monkeypatch.setattr(store, "renewed", flaky)
    monkeypatch.setattr(service, "SAVE_PAUSE_SECONDS", 0)
    assert use(world).access_token
    assert len(tries) == 3


@pytest.mark.parametrize(
    "answer", [(503, {"error": "server_error"}), (200, "not json"), (200, {"token_type": "bearer"})]
)
def test_no_clear_answer_keeps_the_connection_and_does_not_ask_twice(
    world, notes, monkeypatch, answer
):
    connect(world, notes)
    notes.token_answer = answer
    monkeypatch.setattr(service, "WAIT_SECONDS", 0.2)
    for _ in range(2):
        with pytest.raises(TemporarilyUnavailable):
            use(world)
    assert len(notes.token_requests("refresh_token")) == 1
    assert state(world) == ("connected", True)
    notes.token_answer = None
    lapse(world)
    assert use(world).access_token


def test_a_refusal_that_is_not_about_the_sign_in_can_be_retried_at_once(world, notes):
    connect(world, notes)
    notes.token_answer = (429, {"error": "slow_down"})
    with pytest.raises(TemporarilyUnavailable):
        use(world)
    notes.token_answer = None
    assert use(world).access_token


def test_a_token_the_app_rejected_is_renewed_once(world, notes):
    held = connect(world, notes, left=3600)
    fresh = use(world, rejected=held.access)
    assert fresh.access_token != held.access
    # A late rejection of the old one must not spend the new pair.
    assert use(world, rejected=held.access).access_token == fresh.access_token
    assert len(notes.token_requests("refresh_token")) == 1


def test_an_ended_token_without_a_refresh_token_means_signing_in(world, notes):
    connect(world, notes, refresh=False)
    with pytest.raises(SignInRequired):
        use(world)
    assert notes.requests == []
    assert state(world) == ("needs_sign_in", False)


def test_disabling_the_account_stops_it_at_once(world, notes):
    connect(world, notes, left=3600)
    assert use(world)
    world.sql("UPDATE user_accounts SET status = 'disabled' WHERE id = %s", (world.alice,))
    with pytest.raises(AccountInactive):
        use(world)
    assert notes.requests == []


def test_disabling_the_account_during_a_renewal_stops_it_too(world, notes):
    connect(world, notes)
    notes.may_answer.clear()

    async def disabled_half_way() -> None:
        call = asyncio.create_task(service.usable_token(world.ours, world.alice, "notes"))
        await asyncio.to_thread(notes.token_arrived.wait, 10)
        world.sql("UPDATE user_accounts SET status = 'disabled' WHERE id = %s", (world.alice,))
        notes.may_answer.set()
        await call

    with pytest.raises(AccountInactive):
        asyncio.run(disabled_half_way())


def test_nobody_gets_someone_elses(world, notes):
    connect(world, notes, left=3600)
    catalog.put(world.theirs, catalog.get(world.ours, "notes"))

    def ask(tenant: str, user: str):
        return asyncio.run(service.usable_token(tenant, user, "notes"))

    with pytest.raises(NotConnected):
        ask(world.ours, world.bob)
    with pytest.raises(NotConnected):
        ask(world.theirs, world.carol)
    with pytest.raises(AccountInactive):
        ask(world.theirs, world.alice)
    with pytest.raises(AccountInactive):
        ask(world.ours, "not-a-person")


def test_an_app_no_longer_offered_cannot_be_used(world, notes):
    connect(world, notes, left=3600)
    catalog.remove(world.ours, "notes")
    with pytest.raises(UnknownConnector):
        use(world)


@pytest.mark.parametrize("left", [3600, -60])
def test_a_changed_address_never_receives_an_old_token(world, notes, left):
    connect(world, notes, left=left)
    moved = notes.declaration(mcp_url=f"{notes.base}/elsewhere")
    catalog.put(world.ours, catalog.Connector.model_validate(moved))
    with pytest.raises(SignInRequired):
        use(world)
    assert notes.requests == []


@pytest.mark.parametrize(
    "metadata",
    [
        {"token_endpoint": "https://evil.example/token"},
        {"issuer": "https://evil.example"},
    ],
)
def test_the_sign_in_server_cannot_send_a_token_elsewhere(world, notes, metadata):
    connect(world, notes)
    notes.metadata = metadata
    with pytest.raises(TemporarilyUnavailable):
        use(world)
    assert notes.token_requests("refresh_token") == []
    assert state(world) == ("connected", True)


def test_a_redirect_is_not_followed(world, notes):
    connect(world, notes)
    notes.token_answer = (307, {})
    notes.redirect_to = f"{notes.base}/elsewhere"
    with pytest.raises(TemporarilyUnavailable):
        use(world)
    assert [path for _, path, _ in notes.requests if path == "/elsewhere"] == []


def test_nothing_written_or_raised_holds_a_token(world, notes, caplog):
    connect(world, notes)
    said = []
    with caplog.at_level(logging.DEBUG):
        use(world)
        world.sql("UPDATE user_connections SET expires_at = now() - interval '1 minute'")
        notes.refreshes.clear()
        with pytest.raises(SignInRequired) as refused:
            use(world)
        said.append(repr(refused.value) + str(refused.value))
    text = caplog.text + json.dumps(said)
    assert caplog.records
    assert not [secret for secret in notes.secrets if secret in text]
