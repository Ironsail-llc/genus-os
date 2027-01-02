"""Apps that want a client secret as well as PKCE: an admin sets it, people never see it."""

from __future__ import annotations

import asyncio
import io
import logging

import pytest

from robothor.autonomy.store import AutonomyStore
from robothor.connections import catalog, oauth, service, store
from robothor.connections.errors import (
    AppSetupProblem,
    SignInRequired,
    TemporarilyUnavailable,
    UnknownConnector,
)
from robothor.connections.store import Owner
from robothor.connections.tests.test_sign_in import REDIRECT, finish, start
from robothor.connections.tests.test_usable_token import connect, lapse, state, use

pytestmark = pytest.mark.integration

SECRET = "s3:cr+t %/é&="  # every character a careless encoding would break


@pytest.fixture
def notes(world, fake_app, monkeypatch):
    monkeypatch.setenv("GENUS_CONNECTIONS_REDIRECT_URL", REDIRECT)
    catalog.put(world.ours, catalog.Connector.model_validate(fake_app.declaration()))
    catalog.set_client_secret(world.ours, "notes", SECRET)
    fake_app.client_secret = SECRET
    fake_app.secrets.append(SECRET)
    return fake_app


def end_access(world) -> None:
    world.sql("UPDATE user_connections SET expires_at = now() - interval '1 minute'")


@pytest.mark.parametrize(
    ("advertised", "used"),
    [
        (None, "client_secret_basic"),
        (["client_secret_basic"], "client_secret_basic"),
        (["client_secret_post"], "client_secret_post"),
        (["none", "client_secret_post", "client_secret_basic"], "client_secret_basic"),
    ],
)
def test_the_secret_is_sent_the_way_the_server_asks_every_time(world, notes, advertised, used):
    if advertised:
        notes.metadata = {"token_endpoint_auth_methods_supported": advertised}
    url = start(world)
    assert "code_challenge_method=S256" in url
    assert "secret" not in url
    assert finish(world, notes.approve(url)).state == "connected"
    end_access(world)
    assert use(world).access_token in notes.secrets
    assert asyncio.run(service.disconnect(world.ours, world.alice, "notes")) is True
    assert notes.proofs == [
        ("/token", used),
        ("/token", used),
        ("/revoke", used),
        ("/revoke", used),
    ]


def test_revocation_may_want_it_another_way(world, notes):
    notes.metadata = {"revocation_endpoint_auth_methods_supported": ["client_secret_post"]}
    connect(world, notes, left=3600)
    assert asyncio.run(service.disconnect(world.ours, world.alice, "notes")) is True
    assert {how for _, how in notes.proofs} == {"client_secret_post"}


def test_a_server_that_takes_no_secret_we_can_send_is_an_admins_problem(world, notes):
    notes.metadata = {"token_endpoint_auth_methods_supported": ["private_key_jwt"]}
    with pytest.raises(AppSetupProblem):
        start(world)
    connect(world, notes)
    with pytest.raises(AppSetupProblem):
        use(world)
    assert notes.proofs == []
    assert state(world) == ("connected", True)


def test_a_new_secret_does_not_make_anyone_sign_in_again(world, notes):
    connect(world, notes)
    notes.client_secret = "this-years-secret"
    catalog.set_client_secret(world.ours, "notes", "this-years-secret")
    assert use(world).access_token in notes.secrets


@pytest.mark.parametrize(
    "answer",
    [
        None,
        (400, {"error": "invalid_client"}),
        (400, {"error": "unauthorized_client"}),
        (401, "no"),
    ],
)
def test_a_wrong_secret_keeps_everyones_sign_in_until_an_admin_fixes_it(world, notes, answer):
    held = connect(world, notes)
    catalog.set_client_secret(world.ours, "notes", "last-years-secret")
    notes.token_answer = answer
    for _ in range(2):
        with pytest.raises(AppSetupProblem) as refused:
            use(world)
        assert "administrator" in refused.value.message
    assert state(world) == ("connected", True)
    assert held.refresh in notes.refreshes

    notes.token_answer = None
    catalog.set_client_secret(world.ours, "notes", SECRET)
    assert use(world).access_token in notes.secrets


def test_a_wrong_secret_does_not_touch_a_token_that_still_works(world, notes):
    held = connect(world, notes, left=3600)
    catalog.set_client_secret(world.ours, "notes", "last-years-secret")
    assert use(world).access_token == held.access


def test_signing_in_with_a_wrong_secret_says_whose_problem_it_is(world, notes):
    catalog.set_client_secret(world.ours, "notes", None)
    with pytest.raises(AppSetupProblem):
        finish(world, notes.approve(start(world)))


def test_a_renewal_lost_half_way_still_ends_in_signing_in_again(world, notes, monkeypatch):
    """Strict rotation, with a secret: the spent token is tried once more, never in between."""
    held = connect(world, notes)
    alice = Owner(world.ours, world.alice, "notes")
    assert store.claim(alice, store.load(alice).rev)
    asyncio.run(oauth.refresh(catalog.get(world.ours, "notes"), held, SECRET))
    monkeypatch.setattr(service, "WAIT_SECONDS", 0.3)
    with pytest.raises(TemporarilyUnavailable):
        use(world)
    assert len(notes.token_requests("refresh_token")) == 1
    lapse(world)
    with pytest.raises(SignInRequired):
        use(world)
    assert state(world) == ("needs_sign_in", False)


def test_the_secret_is_sealed_to_its_company_and_app(world, notes):
    for tenant, app in ((world.ours, "calendar"), (world.theirs, "notes")):
        catalog.put(tenant, catalog.Connector.model_validate(notes.declaration(id=app)))
    ((declared, sealed),) = world.sql(
        "SELECT declaration::text, sealed_client_secret FROM connector_catalog "
        "WHERE tenant_id = %s AND connector = 'notes'",
        (world.ours,),
    )
    assert "s3:cr" not in declared
    assert SECRET.encode() not in bytes(sealed)
    world.sql("UPDATE connector_catalog SET sealed_client_secret = %s", (bytes(sealed),))
    assert catalog.client_secret(world.ours, "notes") == SECRET
    for tenant, app in ((world.ours, "calendar"), (world.theirs, "notes")):
        with pytest.raises(AppSetupProblem):
            catalog.client_secret(tenant, app)


def test_rotation_seals_it_again(world, notes):
    def sealed() -> bytes:
        ((found,),) = world.sql(
            "SELECT sealed_client_secret FROM connector_catalog WHERE tenant_id = %s",
            (world.ours,),
        )
        return bytes(found)

    before = sealed()
    assert AutonomyStore(world.admin).rotate_resource_keyring() >= 1
    assert sealed()[4 : 4 + sealed()[3]] != before[4 : 4 + before[3]]
    assert catalog.client_secret(world.ours, "notes") == SECRET


def test_it_stays_with_the_client_and_servers_it_was_set_for(world, notes):
    def put(**change) -> str | None:
        catalog.put(world.ours, catalog.Connector.model_validate(notes.declaration(**change)))
        return catalog.client_secret(world.ours, "notes")

    assert put(name="Our notes", scopes=["notes.read"]) == SECRET
    assert put(client_id="another") is None
    catalog.set_client_secret(world.ours, "notes", SECRET)
    assert put(client_id="another", authorization_servers=["https://login.example.com"]) is None


def test_an_admin_sets_it_from_the_shell_without_showing_it(world, notes, monkeypatch, capsys):
    from robothor.cli import _build_parser
    from robothor.cli.connector import cmd_connector

    def run(*argv: str, typed: str = "") -> tuple[int, str]:
        monkeypatch.setattr("sys.stdin", io.StringIO(typed))
        args = _build_parser().parse_args(["connector", *argv, "--tenant", world.ours])
        code = cmd_connector(args)
        said = capsys.readouterr()
        return code, said.out + said.err

    assert run("secret", "notes", "--clear")[0] == 0
    assert "no client secret" in run("list")[1]
    code, said = run("secret", "notes", typed="from-stdin\n")
    assert (code, catalog.client_secret(world.ours, "notes")) == (0, "from-stdin")
    assert "from-stdin" not in said
    listed = run("list")[1]
    assert "client secret set" in listed
    assert "from-stdin" not in listed

    monkeypatch.setenv("NOTES_SECRET", "from-env")
    assert run("secret", "notes", "--from-env", "NOTES_SECRET")[0] == 0
    assert catalog.client_secret(world.ours, "notes") == "from-env"

    for bad in ("", "\n", "two\nlines\n"):
        code, said = run("secret", "notes", typed=bad)
        assert code == 1
        assert "two" not in said
    assert run("secret", "notes", "--from-env", "NOT_SET_ANYWHERE")[0] == 1
    assert run("secret", "absent", typed="x")[0] == 1
    assert catalog.client_secret(world.ours, "notes") == "from-env"
    with pytest.raises(SystemExit):  # there is no way to put it on the command line
        run("secret", "notes", "on-the-command-line")


def test_an_app_that_is_not_offered_has_none(world, notes):
    with pytest.raises(UnknownConnector):
        catalog.set_client_secret(world.ours, "absent", "x")
    catalog.remove(world.ours, "notes")
    assert world.sql("SELECT 1 FROM connector_catalog WHERE tenant_id = %s", (world.ours,)) == []


def test_nothing_written_holds_the_secret(world, notes, caplog):
    with caplog.at_level(logging.DEBUG):
        finish(world, notes.approve(start(world)))
        end_access(world)
        use(world)
        notes.client_secret = "changed-over-there"
        end_access(world)
        with pytest.raises(AppSetupProblem) as refused:
            use(world)
        asyncio.run(service.disconnect(world.ours, world.alice, "notes"))
    text = caplog.text + str(refused.value) + repr(refused.value)
    assert not [s for s in notes.secrets if s in text]
    assert "s3%3Acr" not in text
