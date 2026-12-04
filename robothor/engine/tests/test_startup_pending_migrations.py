"""The engine says so, loudly, when it starts on a database behind its code.

An instance ran for days against a database several migrations behind, every
agent write refused, and nobody was told. The startup check asked
``migrate.status()``, which needs CREATE on the schema; the engine's
least-privilege role has none, so the probe raised and the warning was
swallowed at DEBUG. It could never fire on a correctly configured instance.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import tempfile
from typing import Any
from unittest.mock import AsyncMock

import pytest

from robothor.engine import daemon


class DeniedError(RuntimeError):
    """What psycopg2 raises when the role may not CREATE TABLE."""

    pgcode = "42501"


class _Migration:
    def __init__(self, mid: str) -> None:
        self.migration_id = mid
        self.version = "1"
        self.filename = f"{mid}.sql"
        self.source = "crm"
        self.checksum = "c" * 64


class _Cursor:
    def __init__(self, applied: list[tuple], initialised: bool = True) -> None:
        self._applied = applied
        self._initialised = initialised
        self._result: list[Any] = []

    def execute(self, sql: str, _params: Any = None) -> None:
        if "to_regclass" in sql:
            self._result = [("schema_migrations_v2",) if self._initialised else (None,)]
        else:
            self._result = list(self._applied)

    def fetchone(self) -> Any:
        return self._result[0]

    def fetchall(self) -> list[Any]:
        return list(self._result)


class _SelectOnlyConnection:
    def __init__(self, applied: list[tuple], *, initialised: bool = True) -> None:
        self._applied = applied
        self._initialised = initialised

    def cursor(self) -> _Cursor:
        return _Cursor(self._applied, self._initialised)


@pytest.fixture(autouse=True)
def _no_pending_list_leaks(monkeypatch):
    """The startup check keeps its finding for the alert; restore it after
    each test so no later test's ``main`` inherits a pending list and pages."""
    monkeypatch.setattr(daemon, "_pending_at_startup", [])
    monkeypatch.setattr(daemon, "_ledger_missing_at_startup", False, raising=False)
    monkeypatch.setattr(daemon, "_conflicts_at_startup", [], raising=False)


@pytest.fixture(autouse=True)
def cooldown_dir(tmp_path, monkeypatch):
    """Every test keeps its cooldown stamps in its own directory: a stamp left
    in the real state dir would suppress a later run's page, or a real one."""
    from robothor.settings import reset_settings

    state = tmp_path / "alert-cooldown"
    monkeypatch.setenv("ROBOTHOR_ALERT_STATE_DIR", str(state))
    monkeypatch.setenv("ROBOTHOR_ALERT_FALLBACK_STATE_DIR", str(tmp_path / "fallback"))
    monkeypatch.setenv("ROBOTHOR_ALERT_COOLDOWN_SECONDS", "3600")
    # The last-resort fallback is under the temp dir; keep it in this test's too.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    reset_settings()
    yield state
    reset_settings()


@pytest.fixture
def least_privilege_ledger(monkeypatch):
    """A database one migration behind, reachable only by SELECT."""

    def _denied(*_a: Any, **_k: Any) -> Any:
        raise DeniedError("permission denied for schema public")

    @contextlib.contextmanager
    def _get_connection(*_a: Any, **_k: Any):
        yield _SelectOnlyConnection([("001", "1", "001.sql", "crm", "c" * 64, None)])

    monkeypatch.setattr("robothor.db.migrate.status", _denied)
    monkeypatch.setattr(
        "robothor.db.migrate._discover",
        lambda *_a, **_k: [_Migration("001"), _Migration("120_agent_writes")],
    )
    monkeypatch.setattr("robothor.db.migrate.get_connection", _get_connection)


@pytest.fixture
def uninitialised_ledger(monkeypatch):
    """No ledger table at all, reachable only by SELECT: nothing was ever recorded."""

    def _denied(*_a: Any, **_k: Any) -> Any:
        raise DeniedError("permission denied for schema public")

    @contextlib.contextmanager
    def _get_connection(*_a: Any, **_k: Any):
        yield _SelectOnlyConnection([], initialised=False)

    monkeypatch.setattr("robothor.db.migrate.status", _denied)
    monkeypatch.setattr(
        "robothor.db.migrate._discover",
        lambda *_a, **_k: [_Migration("001"), _Migration("120_agent_writes")],
    )
    monkeypatch.setattr("robothor.db.migrate.get_connection", _get_connection)


@pytest.fixture
def mock_alert(monkeypatch) -> AsyncMock:
    fake = AsyncMock(return_value=True)
    monkeypatch.setattr("robothor.engine.alerts.alert", fake)
    return fake


def test_pending_migrations_are_an_error_even_for_a_least_privilege_role(
    least_privilege_ledger, caplog
) -> None:
    with caplog.at_level(logging.DEBUG, logger=daemon.logger.name):
        daemon._log_pending_migrations()

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    message = errors[0].getMessage()
    assert "120_agent_writes" in message
    assert "genus migrate" in message
    assert "degrade to the older shape" not in message


def test_nothing_pending_logs_no_error_and_raises_no_alert(monkeypatch, caplog, mock_alert):
    monkeypatch.setattr(
        "robothor.db.migrate.status_with_fallback",
        lambda *_a, **_k: [{"migration_id": "001", "status": "applied"}],
    )
    with caplog.at_level(logging.DEBUG, logger=daemon.logger.name):
        daemon._log_pending_migrations()
    asyncio.run(daemon._alert_pending_migrations())

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    mock_alert.assert_not_called()


def test_a_probe_that_fails_for_another_reason_is_a_warning_with_the_reason(
    monkeypatch, caplog
) -> None:
    def _raise(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("ledger unreadable: connection reset")

    monkeypatch.setattr("robothor.db.migrate.status_with_fallback", _raise)
    with caplog.at_level(logging.DEBUG, logger=daemon.logger.name):
        daemon._log_pending_migrations()  # must not raise

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "RuntimeError" in warnings[0].getMessage()
    assert "connection reset" in warnings[0].getMessage()


def test_the_startup_check_hands_its_pending_list_to_the_alert(
    least_privilege_ledger, mock_alert
) -> None:
    daemon._log_pending_migrations()
    asyncio.run(daemon._alert_pending_migrations())

    mock_alert.assert_awaited_once()
    args, kwargs = mock_alert.call_args
    assert "120_agent_writes" in " ".join(str(a) for a in args)


def test_the_alert_pages_once_at_critical_with_a_stable_id(mock_alert) -> None:
    asyncio.run(daemon._alert_pending_migrations(["120_agent_writes"]))

    mock_alert.assert_awaited_once()
    args, kwargs = mock_alert.call_args
    assert args[0] == "critical"
    assert kwargs["alert_id"] == "db-migrations-pending"
    assert kwargs.get("kind")
    body = " ".join(str(a) for a in args[1:])
    assert "120_agent_writes" in body
    assert "genus migrate" in body


def test_an_alert_that_raises_never_breaks_startup(monkeypatch) -> None:
    monkeypatch.setattr(
        "robothor.engine.alerts.alert", AsyncMock(side_effect=RuntimeError("telegram down"))
    )
    asyncio.run(daemon._alert_pending_migrations(["120_agent_writes"]))


def test_an_uninitialised_ledger_is_an_error_for_a_least_privilege_role(
    uninitialised_ledger, caplog
) -> None:
    """A privileged role would see every migration pending and page; the
    least-privilege role must reach the same severity, not a WARNING."""
    with caplog.at_level(logging.DEBUG, logger=daemon.logger.name):
        daemon._log_pending_migrations()

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    message = errors[0].getMessage()
    assert "never been initialised" in message
    assert "genus migrate" in message
    # --adopt-baseline without a side-ledger adopts only the first migration
    # and executes the rest against the restored data, so it is never offered
    # as the fix by itself: the operator first establishes the last migration
    # applied, per the deployment guide, and checks with the doctor.
    assert "if this database was created from a snapshot" not in message
    assert "last migration" in message
    assert "deployment" in message.lower()
    assert "genus doctor --only db.migrations" in message
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


def test_an_uninitialised_ledger_pages_once_and_says_what_is_true(
    uninitialised_ledger, mock_alert
) -> None:
    daemon._log_pending_migrations()
    asyncio.run(daemon._alert_pending_migrations())

    mock_alert.assert_awaited_once()
    args, kwargs = mock_alert.call_args
    assert args[0] == "critical"
    assert kwargs["alert_id"] == "db-migration-ledger-missing"
    body = " ".join(str(a) for a in args[1:])
    assert "never been initialised" in body
    assert "--adopt-baseline" in body
    assert "if this database was created from a snapshot" not in body
    assert "genus doctor --only db.migrations" in body
    assert "pending on this database" not in body
    assert "120_agent_writes" not in body


def test_a_probe_failure_still_does_not_page(monkeypatch, mock_alert) -> None:
    def _raise(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("connection reset")

    monkeypatch.setattr("robothor.db.migrate.status_with_fallback", _raise)
    daemon._log_pending_migrations()
    asyncio.run(daemon._alert_pending_migrations())

    mock_alert.assert_not_called()


# ── the cooldown survives a restart ─────────────────────────────────────────


def _start(pending: list[str] | None = None) -> None:
    """One engine start's alert step, as a fresh process would run it."""
    asyncio.run(daemon._alert_pending_migrations(pending))


def _age_stamps(state_dir, seconds: float) -> None:
    import os
    import time

    then = time.time() - seconds
    for stamp in state_dir.iterdir():
        os.utime(stamp, (then, then))


def test_a_restart_inside_the_cooldown_does_not_page_again(mock_alert, caplog) -> None:
    _start(["120_agent_writes"])
    with caplog.at_level(logging.INFO, logger=daemon.logger.name):
        _start(["120_agent_writes"])

    assert mock_alert.await_count == 1
    assert any(
        "db-migrations-pending" in r.getMessage() and r.levelno == logging.INFO
        for r in caplog.records
    )


def test_a_crash_loop_on_a_behind_database_pages_once(least_privilege_ledger, mock_alert):
    for _ in range(3):
        daemon._log_pending_migrations()
        _start()
    assert mock_alert.await_count == 1


def test_a_restart_after_the_cooldown_pages_again(mock_alert, cooldown_dir) -> None:
    _start(["120_agent_writes"])
    _age_stamps(cooldown_dir, 3601)
    _start(["120_agent_writes"])
    assert mock_alert.await_count == 2


def test_a_different_pending_set_pages_inside_the_cooldown(mock_alert) -> None:
    _start(["120_agent_writes"])
    _start(["120_agent_writes", "121_more"])
    assert mock_alert.await_count == 2


@pytest.mark.parametrize("outcome", [False, RuntimeError("telegram down")])
def test_an_undelivered_page_is_not_stamped(monkeypatch, outcome) -> None:
    first = (
        AsyncMock(side_effect=outcome)
        if isinstance(outcome, Exception)
        else AsyncMock(return_value=outcome)
    )
    monkeypatch.setattr("robothor.engine.alerts.alert", first)
    _start(["120_agent_writes"])

    second = AsyncMock(return_value=True)
    monkeypatch.setattr("robothor.engine.alerts.alert", second)
    _start(["120_agent_writes"])
    second.assert_awaited_once()


def test_an_unusable_state_dir_fails_open(monkeypatch, tmp_path, mock_alert) -> None:
    """A duplicate page is better than silence: a cooldown that cannot be read
    or written never suppresses, and never raises into startup."""
    from robothor.settings import reset_settings

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    monkeypatch.setenv("ROBOTHOR_ALERT_STATE_DIR", str(blocker / "cooldown"))
    monkeypatch.setenv("ROBOTHOR_ALERT_FALLBACK_STATE_DIR", str(blocker / "fallback"))
    reset_settings()

    _start(["120_agent_writes"])
    _start(["120_agent_writes"])
    assert mock_alert.await_count == 2


def test_the_ledger_missing_page_is_held_across_restarts_too(
    uninitialised_ledger, mock_alert, cooldown_dir
) -> None:
    for _ in range(2):
        daemon._log_pending_migrations()
        _start()
    assert mock_alert.await_count == 1
    assert mock_alert.call_args.kwargs["alert_id"] == "db-migration-ledger-missing"

    _age_stamps(cooldown_dir, 3601)
    daemon._log_pending_migrations()
    _start()
    assert mock_alert.await_count == 2


# ── where the stamp lives when the shared state dir is root's ───────────────

needs_non_root = pytest.mark.skipif(
    os.getuid() == 0, reason="root writes a 0555 directory; cannot simulate it"
)


def _root_owned_primary(tmp_path, monkeypatch, *, runtime_writable: bool = True):
    """The shared state dir as the root-run pager leaves it: present, not ours
    to write. Its parent stands in for the engine's runtime directory."""
    from robothor.settings import reset_settings

    runtime = tmp_path / "run"
    primary = runtime / "alert-cooldown"
    primary.mkdir(parents=True)
    primary.chmod(0o555)
    if not runtime_writable:
        runtime.chmod(0o555)
    monkeypatch.setenv("ROBOTHOR_ALERT_STATE_DIR", str(primary))
    monkeypatch.setenv("ROBOTHOR_ALERT_FALLBACK_STATE_DIR", "")
    reset_settings()
    return runtime


def _stamps_under(directory) -> list:
    return [p for p in directory.rglob("*") if p.is_file()] if directory.exists() else []


@needs_non_root
def test_a_root_owned_state_dir_falls_back_into_the_runtime_dir(
    tmp_path, monkeypatch, mock_alert
) -> None:
    """Not into /tmp: the engine unit has PrivateTmp, which systemd wipes on
    every restart, so a stamp there cannot hold a page across a crash loop."""
    runtime = _root_owned_primary(tmp_path, monkeypatch)
    try:
        _start(["120_agent_writes"])
        _start(["120_agent_writes"])
    finally:
        (runtime / "alert-cooldown").chmod(0o755)

    assert mock_alert.await_count == 1
    assert _stamps_under(runtime / "engine-alert-cooldown")
    assert not _stamps_under(tmp_path / "tmp")


@needs_non_root
def test_an_explicit_fallback_dir_still_wins(tmp_path, monkeypatch, mock_alert) -> None:
    from robothor.settings import reset_settings

    runtime = _root_owned_primary(tmp_path, monkeypatch)
    chosen = tmp_path / "chosen"
    monkeypatch.setenv("ROBOTHOR_ALERT_FALLBACK_STATE_DIR", str(chosen))
    reset_settings()
    try:
        _start(["120_agent_writes"])
    finally:
        (runtime / "alert-cooldown").chmod(0o755)

    assert _stamps_under(chosen)
    assert not _stamps_under(runtime / "engine-alert-cooldown")


@needs_non_root
def test_without_a_usable_runtime_dir_the_temp_fallback_still_holds(
    tmp_path, monkeypatch, mock_alert
) -> None:
    """In a container /tmp is an emptyDir that survives a container restart,
    so it is still the right last resort."""
    runtime = _root_owned_primary(tmp_path, monkeypatch, runtime_writable=False)
    try:
        _start(["120_agent_writes"])
        _start(["120_agent_writes"])
    finally:
        runtime.chmod(0o755)
        (runtime / "alert-cooldown").chmod(0o755)

    assert mock_alert.await_count == 1
    assert _stamps_under(tmp_path / "tmp")


# ── review round: secrets, a runnable diagnostic, and ledger conflicts ──────

_DSN = "postgresql://user:SECRET@host/db"


def test_a_probe_failure_never_logs_a_connection_string(monkeypatch, caplog, mock_alert):
    def _raise(*_a: Any, **_k: Any) -> Any:
        raise ConnectionError(f"Cannot connect to PostgreSQL via {_DSN}: timeout")

    monkeypatch.setattr("robothor.db.migrate.status_with_fallback", _raise)
    with caplog.at_level(logging.DEBUG):
        daemon._log_pending_migrations()
        _start()

    assert "SECRET" not in caplog.text
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings and "ConnectionError" in warnings[0].getMessage()
    mock_alert.assert_not_called()


def test_an_alert_failure_never_logs_a_connection_string(monkeypatch, caplog) -> None:
    monkeypatch.setattr(
        "robothor.engine.alerts.alert", AsyncMock(side_effect=RuntimeError(f"via {_DSN}"))
    )
    with caplog.at_level(logging.DEBUG):
        _start(["120_agent_writes"])
    assert "SECRET" not in caplog.text


def test_a_probe_failure_names_a_check_the_service_role_can_run(monkeypatch, caplog):
    """`genus migrate --status` calls the privileged status(); the doctor
    falls back to SELECT, so it works with the engine's own credentials."""

    def _raise(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("connection reset")

    monkeypatch.setattr("robothor.db.migrate.status_with_fallback", _raise)
    with caplog.at_level(logging.DEBUG, logger=daemon.logger.name):
        daemon._log_pending_migrations()

    text = " ".join(r.getMessage() for r in caplog.records)
    assert "genus doctor --only db.migrations" in text
    assert "genus migrate --status" not in text


def _ledger_rows(monkeypatch, rows: list[dict]) -> None:
    monkeypatch.setattr("robothor.db.migrate.status_with_fallback", lambda *_a, **_k: rows)


_PENDING_BESIDE_AHEAD = [
    {"migration_id": "001", "status": "applied"},
    {"migration_id": "120_agent_writes", "status": "pending"},
    {"migration_id": "999_newer_feature", "status": "AHEAD"},
]


def test_pending_beside_a_conflict_names_the_conflict_and_the_doctor(
    monkeypatch, caplog, mock_alert
) -> None:
    """The migrator refuses this ledger even as the schema owner, so "run
    genus migrate" is advice that fails. Name the verdict, send them to the
    doctor's recovery guidance."""
    _ledger_rows(monkeypatch, _PENDING_BESIDE_AHEAD)
    with caplog.at_level(logging.DEBUG, logger=daemon.logger.name):
        daemon._log_pending_migrations()
    _start()

    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "999_newer_feature" in errors[0] and "AHEAD" in errors[0]
    assert "genus doctor --only db.migrations" in errors[0]
    assert "Run `genus migrate` as the account" not in errors[0]

    mock_alert.assert_awaited_once()
    args, kwargs = mock_alert.call_args
    body = " ".join(str(a) for a in args[1:])
    assert "AHEAD" in body and "genus doctor --only db.migrations" in body
    assert "Fix: run `genus migrate`" not in body
    assert kwargs["alert_id"] != "db-migrations-pending"


def test_a_conflict_with_nothing_pending_is_still_an_error_and_a_page(
    monkeypatch, caplog, mock_alert
) -> None:
    _ledger_rows(
        monkeypatch,
        [
            {"migration_id": "001", "status": "applied"},
            {"migration_id": "037_x", "status": "DRIFT"},
        ],
    )
    with caplog.at_level(logging.DEBUG, logger=daemon.logger.name):
        daemon._log_pending_migrations()
    _start()

    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and "037_x" in errors[0] and "DRIFT" in errors[0]
    mock_alert.assert_awaited_once()


def test_a_changed_conflict_pages_again_inside_the_cooldown(monkeypatch, mock_alert) -> None:
    _ledger_rows(monkeypatch, _PENDING_BESIDE_AHEAD)
    daemon._log_pending_migrations()
    _start()
    daemon._log_pending_migrations()
    _start()
    assert mock_alert.await_count == 1

    _ledger_rows(
        monkeypatch,
        [
            {"migration_id": "120_agent_writes", "status": "pending"},
            {"migration_id": "037_x", "status": "DRIFT"},
        ],
    )
    daemon._log_pending_migrations()
    _start()
    assert mock_alert.await_count == 2


@needs_non_root
def test_a_fallback_writable_by_others_is_refused_and_the_page_still_goes(
    tmp_path, monkeypatch, mock_alert
) -> None:
    """mkdir(exist_ok=True) does not chmod an existing directory, so a
    group-writable one would let another user plant a stamp and suppress a
    page. Refuse it: no stamp, so every start pages."""
    from robothor.settings import reset_settings

    runtime = _root_owned_primary(tmp_path, monkeypatch)
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o770)
    monkeypatch.setenv("ROBOTHOR_ALERT_FALLBACK_STATE_DIR", str(shared))
    reset_settings()
    try:
        _start(["120_agent_writes"])
        _start(["120_agent_writes"])
    finally:
        (runtime / "alert-cooldown").chmod(0o755)

    assert mock_alert.await_count == 2
    assert not _stamps_under(shared)


@needs_non_root
def test_a_world_writable_primary_is_not_trusted_either(tmp_path, monkeypatch, mock_alert):
    from robothor.settings import reset_settings

    runtime = tmp_path / "run"
    primary = runtime / "alert-cooldown"
    primary.mkdir(parents=True)
    primary.chmod(0o777)
    monkeypatch.setenv("ROBOTHOR_ALERT_STATE_DIR", str(primary))
    monkeypatch.setenv("ROBOTHOR_ALERT_FALLBACK_STATE_DIR", "")
    reset_settings()

    _start(["120_agent_writes"])

    assert not _stamps_under(primary)
    assert _stamps_under(runtime / "engine-alert-cooldown")


# ── a rollback is not an incident ───────────────────────────────────────────


def test_a_schema_only_ahead_of_this_release_is_a_warning_not_a_page(
    monkeypatch, caplog, mock_alert
) -> None:
    """AHEAD alone is what a supported rollback leaves: the migrator starts
    with a warning, `genus migrate --status` succeeds, and the doctor says
    the release runs. Paging "writes may be refused" there would be false."""
    _ledger_rows(
        monkeypatch,
        [
            {"migration_id": "001", "status": "applied"},
            {"migration_id": "999_newer_feature", "status": "AHEAD"},
        ],
    )
    with caplog.at_level(logging.DEBUG, logger=daemon.logger.name):
        daemon._log_pending_migrations()
    _start()

    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "999_newer_feature" in warnings[0] and "roll forward" in warnings[0]
    mock_alert.assert_not_called()


@pytest.mark.parametrize(
    "row",
    [
        {"migration_id": "998_gone", "status": "MISSING"},
        {"migration_id": "001_baseline", "status": "baseline-unadopted"},
    ],
)
def test_other_conflicts_alone_still_page(monkeypatch, caplog, mock_alert, row) -> None:
    _ledger_rows(monkeypatch, [{"migration_id": "002", "status": "applied"}, row])
    with caplog.at_level(logging.DEBUG, logger=daemon.logger.name):
        daemon._log_pending_migrations()
    _start()

    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and row["migration_id"] in errors[0]
    mock_alert.assert_awaited_once()
    assert mock_alert.call_args.kwargs["alert_id"] == "db-migration-ledger-conflict"


def test_the_reload_handler_is_installed_before_any_startup_page() -> None:
    """A page can take tens of seconds when its channels are down; until the
    SIGHUP handler is installed a reload terminates the process."""
    import inspect

    source = inspect.getsource(daemon.main)
    installed = source.index("_install_plugin_reload_signal()")
    assert installed < source.index("await _announce_startup(")
    assert installed < source.index("await _alert_pending_migrations()")
    assert installed < source.index("await _maybe_run_alert_selftest()")
