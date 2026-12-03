"""Reading the migration ledger as a role that may not write to it.

``migrate.status()`` creates its ledger table if it is absent and takes an
advisory lock, so the least-privilege role the services connect as cannot call
it: PostgreSQL refuses with SQLSTATE 42501. A caller that treats that refusal
as "status unknown" can never report a pending migration on a correctly
configured instance. The read-only path answers the same question with SELECT.
"""

from __future__ import annotations

import contextlib
from typing import Any

import pytest

from robothor.db import migrate


class DeniedError(RuntimeError):
    """What psycopg2 raises when the role may not CREATE TABLE."""

    pgcode = "42501"


class _Migration:
    def __init__(self, mid: str, version: str = "1", checksum: str = "c" * 64) -> None:
        self.migration_id = mid
        self.version = version
        self.filename = f"{mid}.sql"
        self.source = "crm"
        self.checksum = checksum


class _Cursor:
    def __init__(self, conn: _Ledger) -> None:
        self._conn = conn
        self._result: list[Any] = []

    def execute(self, sql: str, _params: Any = None) -> None:
        text = " ".join(sql.split())
        self._conn.statements.append(text)
        if text.startswith("SELECT to_regclass"):
            self._result = [(migrate._HISTORY_TABLE,) if self._conn.initialised else (None,)]
        else:
            self._result = list(self._conn.applied)

    def fetchone(self) -> Any:
        return self._result[0] if self._result else None

    def fetchall(self) -> list[Any]:
        return list(self._result)


class _Ledger:
    """A connection that answers only SELECTs, as the service role's would."""

    def __init__(self, applied: list[tuple], *, initialised: bool = True) -> None:
        self.applied = applied
        self.initialised = initialised
        self.statements: list[str] = []

    def cursor(self) -> _Cursor:
        return _Cursor(self)


def _deny_status(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(*_a: Any, **_k: Any) -> Any:
        raise DeniedError("permission denied for schema public")

    monkeypatch.setattr(migrate, "status", _raise)


def _discovered(monkeypatch: pytest.MonkeyPatch, *migrations: _Migration) -> None:
    monkeypatch.setattr(migrate, "_discover", lambda *_a, **_k: list(migrations))


def _pooled(monkeypatch: pytest.MonkeyPatch, conn: _Ledger) -> None:
    @contextlib.contextmanager
    def _get_connection(*_a: Any, **_k: Any):
        yield conn

    monkeypatch.setattr(migrate, "get_connection", _get_connection)


def test_readonly_status_reports_pending_using_select_only(monkeypatch) -> None:
    _discovered(monkeypatch, _Migration("001"), _Migration("120_new"))
    conn = _Ledger([("001", "1", "001.sql", "crm", "c" * 64, None)])

    rows = migrate.readonly_status(connection=conn)

    assert {"migration_id": "120_new", "status": "pending"} in rows
    assert {"migration_id": "001", "status": "applied"} in rows
    assert all(stmt.startswith("SELECT") for stmt in conn.statements)


def test_readonly_status_raises_when_the_ledger_was_never_created(monkeypatch) -> None:
    _discovered(monkeypatch, _Migration("001"))
    with pytest.raises(migrate.LedgerNotInitialisedError):
        migrate.readonly_status(connection=_Ledger([], initialised=False))


def test_fallback_reads_the_ledger_when_the_role_cannot_create_tables(monkeypatch) -> None:
    _deny_status(monkeypatch)
    _discovered(monkeypatch, _Migration("001"), _Migration("120_new"))
    _pooled(monkeypatch, _Ledger([("001", "1", "001.sql", "crm", "c" * 64, None)]))

    rows = migrate.status_with_fallback()

    assert [r["migration_id"] for r in rows if r["status"] == "pending"] == ["120_new"]


def test_fallback_prefers_the_migrator_where_it_is_allowed(monkeypatch) -> None:
    monkeypatch.setattr(
        migrate, "status", lambda *_a, **_k: [{"migration_id": "001", "status": "applied"}]
    )
    assert migrate.status_with_fallback() == [{"migration_id": "001", "status": "applied"}]


def test_fallback_does_not_swallow_any_other_error(monkeypatch) -> None:
    def _raise(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("the manifest is missing")

    monkeypatch.setattr(migrate, "status", _raise)
    with pytest.raises(RuntimeError, match="manifest is missing"):
        migrate.status_with_fallback()
