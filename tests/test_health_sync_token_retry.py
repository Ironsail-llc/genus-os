"""The health sync retries a transient cached-token load before paging.

Loading cached Garmin tokens makes a network call. A timeout there is not an
auth failure, so ``get_client`` retries it; a missing token file cannot be
fixed by retrying, so it exits at once. Both paths end in ``sys.exit(1)``
when no interactive login was asked for, which is what pages the operator.

These run in the unit suite, off any database: the health package's own test
directory binds a test database in its conftest. The Garmin client library is
an optional dependency, so it is stubbed when it is not installed.
"""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock

import pytest


def _garmin_stubs() -> dict[str, types.ModuleType]:
    """Stand-ins for the optional Garmin client modules ``sync`` imports."""
    garminconnect = types.ModuleType("garminconnect")
    garminconnect.Garmin = MagicMock  # type: ignore[attr-defined]
    garth = types.ModuleType("garth")
    garth_exc = types.ModuleType("garth.exc")

    class GarthHTTPError(Exception):
        pass

    garth_exc.GarthHTTPError = GarthHTTPError  # type: ignore[attr-defined]
    garth.exc = garth_exc  # type: ignore[attr-defined]
    return {"garminconnect": garminconnect, "garth": garth, "garth.exc": garth_exc}


@pytest.fixture
def sync(monkeypatch):
    """``robothor.health.sync``, importable whether or not the Garmin client is.

    The stubs live only for this test, and a module imported against them is
    dropped afterwards, so the health package's own tests still see the real
    install state (and skip when the client is missing).
    """
    import importlib

    try:
        import garminconnect  # noqa: F401
        import garth.exc  # noqa: F401
    except ImportError:
        for name, module in _garmin_stubs().items():
            monkeypatch.setitem(sys.modules, name, module)
        monkeypatch.delitem(sys.modules, "robothor.health.sync", raising=False)
        module = importlib.import_module("robothor.health.sync")
        yield module
        sys.modules.pop("robothor.health.sync", None)
        import robothor.health

        if getattr(robothor.health, "sync", None) is module:
            delattr(robothor.health, "sync")
        return
    yield importlib.import_module("robothor.health.sync")


def _garmin_factory(outcomes):
    """A ``Garmin()`` stand-in whose token load follows ``outcomes`` in order."""
    calls = iter(outcomes)
    made: list[MagicMock] = []

    def make():
        client = MagicMock()
        outcome = next(calls)

        def load(_dir):
            if isinstance(outcome, BaseException):
                raise outcome

        client.garth.load.side_effect = load
        client.garth.profile = {"displayName": "alice", "fullName": "Alice"}
        made.append(client)
        return client

    return make, made


@pytest.fixture
def sleeps(monkeypatch, sync) -> list[float]:
    recorded: list[float] = []
    monkeypatch.setattr(sync.time, "sleep", recorded.append)
    return recorded


def test_a_transient_failure_then_success_returns_the_client(monkeypatch, tmp_path, sleeps, sync):
    make, made = _garmin_factory([TimeoutError("blip"), None])
    monkeypatch.setattr(sync, "Garmin", make)

    client = sync.get_client(token_dir=tmp_path)

    assert client.display_name == "alice"
    assert len(made) == 2
    assert len(sleeps) == 1


def test_missing_tokens_exit_without_retrying(monkeypatch, tmp_path, sleeps, sync):
    make, made = _garmin_factory([FileNotFoundError("no tokens")])
    monkeypatch.setattr(sync, "Garmin", make)

    with pytest.raises(SystemExit) as exited:
        sync.get_client(token_dir=tmp_path)

    assert exited.value.code == 1
    assert len(made) == 1
    assert sleeps == []


def test_persistent_failure_exits_after_three_attempts(monkeypatch, tmp_path, sleeps, sync):
    make, made = _garmin_factory([TimeoutError("down")] * 3)
    monkeypatch.setattr(sync, "Garmin", make)

    with pytest.raises(SystemExit) as exited:
        sync.get_client(token_dir=tmp_path)

    assert exited.value.code == 1
    assert len(made) == 3
    assert len(sleeps) == 2
