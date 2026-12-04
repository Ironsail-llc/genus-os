"""The database category, including the fresh-install defect it exists for.

``db.rbac_service_role`` is the check that would have caught the WildClawBench
container in which every agent was denied every tool. Its repair executes
migration 107's own SQL rather than a copy of the INSERT, so the two cannot
drift -- and that is asserted here, because a hand-copied statement is exactly
the failure mode this project keeps paying for.
"""

from __future__ import annotations

import asyncio

import pytest

from robothor.doctor.checks import database as db_checks
from robothor.doctor.tests.conftest import fake_db, make_ctx


def _check(check_id: str):
    return next(check for check in db_checks.CHECKS if check.id == check_id)


def _run(check_id: str, ctx):
    return asyncio.run(_check(check_id).run(ctx))


# ── db.connect ───────────────────────────────────────────────────────────────


def test_connect_passes_and_names_the_database() -> None:
    ctx = make_ctx(db_factory=fake_db([(1,)]))
    result = _run("db.connect", ctx)
    assert result.status == "pass"
    assert "robothor_memory" in result.detail


def test_connect_fails_without_leaking_the_dsn() -> None:
    """A psycopg2 error message carries the connection string, and a
    connection string carries a password."""
    boom = RuntimeError("could not connect: password=hunter2 host=db.internal")
    ctx = make_ctx(db_factory=fake_db(error=boom))
    result = _run("db.connect", ctx)
    assert result.status == "fail"
    assert "hunter2" not in result.detail
    assert "db.internal" not in result.detail
    assert "RuntimeError" in result.detail


# ── db.migrations ────────────────────────────────────────────────────────────


def _status_rows(monkeypatch, rows):
    monkeypatch.setattr(db_checks, "_migration_rows", lambda _ctx: rows)


def test_migrations_pass_when_everything_is_applied(monkeypatch) -> None:
    _status_rows(monkeypatch, [{"migration_id": "001", "status": "applied"}])
    result = _run("db.migrations", make_ctx())
    assert result.status == "pass"
    assert result.fixable is False


def test_pending_migrations_fail_and_say_they_are_repairable(monkeypatch) -> None:
    _status_rows(
        monkeypatch,
        [
            {"migration_id": "001", "status": "applied"},
            {"migration_id": "114", "status": "pending"},
        ],
    )
    result = _run("db.migrations", make_ctx())
    assert result.status == "fail"
    assert result.fixable is True
    assert "114" in result.detail
    assert "genus migrate" in result.detail


def test_drift_fails_and_is_explicitly_not_repairable(monkeypatch) -> None:
    """Applying migrations cannot fix a checksum that no longer matches, and a
    --fix that tried would write a schema no migration produces."""
    _status_rows(monkeypatch, [{"migration_id": "037", "status": "DRIFT"}])
    result = _run("db.migrations", make_ctx())
    assert result.status == "fail"
    assert result.fixable is False
    assert "037" in result.detail


def test_drift_says_who_can_run_the_status_command_it_names(monkeypatch) -> None:
    """`genus migrate --status` calls the privileged status(); the doctor
    usually runs as the least-privilege role, so say who must run it."""
    _status_rows(monkeypatch, [{"migration_id": "037", "status": "DRIFT"}])
    result = _run("db.migrations", make_ctx())
    assert "genus migrate --status" in result.detail
    assert "owns the schema" in result.detail


def test_a_ledger_row_this_checkout_does_not_ship_fails(monkeypatch) -> None:
    _status_rows(monkeypatch, [{"migration_id": "999", "status": "MISSING"}])
    result = _run("db.migrations", make_ctx())
    assert result.status == "fail"
    assert result.fixable is False


class DeniedError(RuntimeError):
    """What psycopg2 raises when the role may not CREATE TABLE."""

    pgcode = "42501"


def _deny_status(monkeypatch) -> None:
    """`migrate.status()` creates its ledger table if absent and takes an
    advisory lock, so the least-privilege service role cannot call it."""

    def _raise(*_args, **_kwargs):
        raise DeniedError("permission denied for schema public")

    monkeypatch.setattr("robothor.db.migrate.status", _raise)


def _ledger(applied: list[tuple], *, table: str = "schema_migrations_v2"):
    """A fake ledger: to_regclass answers first, then the applied rows."""
    return fake_db([(table,), *applied])


def _discovered(monkeypatch, *migrations) -> None:
    monkeypatch.setattr("robothor.db.migrate._discover", lambda *_a, **_k: list(migrations))


class _Migration:
    def __init__(self, mid, version="1", filename=None, source="crm", checksum="c" * 64):
        self.migration_id = mid
        self.version = version
        self.filename = filename or f"{mid}.sql"
        self.source = source
        self.checksum = checksum


def test_a_role_that_cannot_create_a_table_still_gets_a_real_verdict(monkeypatch) -> None:
    """The whole point of the check. `status()` needs CREATE; the recommended
    deployment runs the services as a role that deliberately lacks it, so a
    skip there makes this check inert on exactly the instances it was written
    for. A SELECT answers the same question."""
    _deny_status(monkeypatch)
    _discovered(monkeypatch, _Migration("114"))
    ctx = make_ctx(db_factory=_ledger([]))

    result = _run("db.migrations", ctx)
    assert result.status == "fail"
    assert result.fixable is True
    assert "114" in result.detail


def test_the_read_only_path_sees_an_applied_ledger_as_clean(monkeypatch) -> None:
    _deny_status(monkeypatch)
    _discovered(monkeypatch, _Migration("114"))
    ctx = make_ctx(db_factory=_ledger([("114", "1", "114.sql", "crm", "c" * 64, None)]))

    result = _run("db.migrations", ctx)
    assert result.status == "pass"


def test_the_read_only_path_detects_drift(monkeypatch) -> None:
    _deny_status(monkeypatch)
    _discovered(monkeypatch, _Migration("114", checksum="c" * 64))
    ctx = make_ctx(db_factory=_ledger([("114", "1", "114.sql", "crm", "d" * 64, None)]))

    result = _run("db.migrations", ctx)
    assert result.status == "fail"
    assert result.fixable is False
    assert "DRIFT" in result.detail


def test_the_read_only_path_detects_a_row_this_checkout_does_not_ship(monkeypatch) -> None:
    _deny_status(monkeypatch)
    _discovered(monkeypatch, _Migration("114"))
    ctx = make_ctx(
        db_factory=_ledger(
            [
                ("114", "1", "114.sql", "crm", "c" * 64, None),
                ("999", "9", "999.sql", "crm", "e" * 64, None),
            ]
        )
    )

    result = _run("db.migrations", ctx)
    assert result.status == "fail"
    assert "999" in result.detail
    assert result.fixable is False


def test_a_schema_ahead_of_this_release_is_named_as_a_rollback_not_a_mystery(monkeypatch) -> None:
    """After a rollback the ledger holds a later release's migrations. The
    release runs (the migrator lets it), but the doctor still says so: the code
    is older than the schema until the release is rolled forward."""
    _status_rows(
        monkeypatch,
        [
            {"migration_id": "001", "status": "applied"},
            {"migration_id": "999_newer_feature", "status": "AHEAD"},
        ],
    )
    result = _run("db.migrations", make_ctx())
    assert result.status == "fail"
    assert result.fixable is False
    assert "999_newer_feature" in result.detail
    assert "newer" in result.detail and "roll" in result.detail


def test_a_newer_row_beside_a_pending_one_is_reported_as_the_refusal_it_is(monkeypatch) -> None:
    """The migrator refuses this ledger (a known migration pending next to a
    newer one), so the doctor must not say the release runs, and must not hide
    the pending migration or offer a fix the migrator would refuse."""
    _status_rows(
        monkeypatch,
        [
            {"migration_id": "001", "status": "applied"},
            {"migration_id": "002_known", "status": "pending"},
            {"migration_id": "999_newer_feature", "status": "AHEAD"},
        ],
    )
    result = _run("db.migrations", make_ctx())
    assert result.status == "fail"
    assert result.fixable is False
    assert "002_known" in result.detail and "999_newer_feature" in result.detail
    assert "refuse" in result.detail
    assert "release runs" not in result.detail


def test_the_read_only_path_reports_a_newer_row_as_ahead(monkeypatch) -> None:
    _deny_status(monkeypatch)
    _discovered(monkeypatch, _Migration("114", version="114"))
    ctx = make_ctx(
        db_factory=_ledger(
            [
                ("114", "114", "114.sql", "crm", "c" * 64, None),
                ("115_newer", "115", "115_newer.sql", "crm", "e" * 64, None),
            ]
        )
    )

    rows = db_checks._readonly_rows(ctx)

    assert {"migration_id": "115_newer", "status": "AHEAD"} in rows


def test_an_uninitialised_ledger_is_a_required_failure_never_a_skip(monkeypatch) -> None:
    """No ledger table means no migration has ever been recorded, which on a
    database that holds data is the most serious version of this finding. It
    must not read as 'not applicable'."""
    _deny_status(monkeypatch)
    _discovered(monkeypatch, _Migration("114"))
    ctx = make_ctx(db_factory=fake_db([(None,)]))

    result = _run("db.migrations", ctx)
    assert result.status == "fail"
    assert "never been initialised" in result.detail
    assert "genus migrate" in result.detail


def test_the_check_never_skips_for_lack_of_privilege(monkeypatch) -> None:
    """A one-line regression guard for the finding this replaced: a skip here
    made the check unable to fail on any correctly configured instance."""
    _deny_status(monkeypatch)
    _discovered(monkeypatch, _Migration("114"))
    for factory in (_ledger([]), fake_db([(None,)])):
        assert _run("db.migrations", make_ctx(db_factory=factory)).status != "skip"


def test_a_privileged_role_still_uses_the_migrator_itself(monkeypatch) -> None:
    """The read-only path is a FALLBACK. Where `status()` works it is the
    authority: it also reconciles the legacy ledger and spots an unadopted
    baseline, which a plain SELECT cannot."""
    calls: list[str] = []

    def _status(*_a, **_k):
        calls.append("status")
        return [{"migration_id": "114", "status": "applied"}]

    monkeypatch.setattr("robothor.db.migrate.status", _status)
    result = _run("db.migrations", make_ctx(db_factory=fake_db([(1,)])))
    assert calls == ["status"]
    assert result.status == "pass"


def test_any_other_ledger_error_is_still_a_failure(monkeypatch) -> None:
    def _raise(*_a, **_k):
        raise RuntimeError("the manifest is missing")

    monkeypatch.setattr("robothor.db.migrate.status", _raise)
    result = _run("db.migrations", make_ctx())
    assert result.status == "fail"
    assert "RuntimeError" in result.detail


def test_the_migration_fix_reruns_the_check_and_it_passes(monkeypatch) -> None:
    from robothor.doctor.runner import run_sync

    state = {"applied": False}

    def _rows(_ctx):
        if state["applied"]:
            return [{"migration_id": "114", "status": "applied"}]
        return [{"migration_id": "114", "status": "pending"}]

    def _apply():
        state["applied"] = True
        return ["114"]

    monkeypatch.setattr(db_checks, "_migration_rows", _rows)
    monkeypatch.setattr("robothor.db.migrate.apply", _apply)

    report = run_sync(make_ctx(fix=True), checks=[_check("db.migrations")])
    assert state["applied"] is True
    assert report.results[0].status == "pass"
    assert report.exit_code == 0


def test_a_repair_the_database_user_may_not_perform_stays_a_failure(monkeypatch) -> None:
    from robothor.doctor.runner import run_sync

    _status_rows(monkeypatch, [{"migration_id": "114", "status": "pending"}])

    def _refuse():
        raise PermissionError("permission denied for table schema_migrations")

    monkeypatch.setattr("robothor.db.migrate.apply", _refuse)
    report = run_sync(make_ctx(fix=True), checks=[_check("db.migrations")])
    assert report.results[0].status == "fail"
    assert "PermissionError" in report.results[0].detail


# ── db.rbac_service_role ─────────────────────────────────────────────────────


def test_a_seeded_service_role_passes() -> None:
    ctx = make_ctx(db_factory=fake_db([(1,)]))
    result = _run("db.rbac_service_role", ctx)
    assert result.status == "pass"
    assert "1 permission rule" in result.detail


def test_an_unseeded_service_role_fails_and_explains_the_consequence() -> None:
    ctx = make_ctx(db_factory=fake_db([(0,)]))
    result = _run("db.rbac_service_role", ctx)
    assert result.status == "fail"
    assert result.fixable is True
    assert "denied every tool" in result.detail
    assert db_checks.SERVICE_ROLE_MIGRATION in result.detail


def test_a_missing_rbac_table_is_a_failure_not_a_crash() -> None:
    ctx = make_ctx(db_factory=fake_db([(0,)], error=RuntimeError('relation "role_permissions"')))
    result = _run("db.rbac_service_role", ctx)
    assert result.status == "fail"
    assert "RuntimeError" in result.detail


def test_the_service_role_fix_executes_the_migrations_own_sql(monkeypatch) -> None:
    """Not a copy of the INSERT. A statement hand-copied beside the migration
    it mirrors is how the two end up describing different databases."""
    from robothor.doctor.runner import run_sync

    state = {"seeded": 0}
    factory = fake_db([(0,), (1,)])

    seen: list[str] = []
    real = db_checks._migration_sql

    def _spy(name: str) -> str:
        state["seeded"] += 1
        sql = real(name)
        seen.append(sql)
        return sql

    monkeypatch.setattr(db_checks, "_migration_sql", _spy)
    report = run_sync(
        make_ctx(fix=True, db_factory=factory), checks=[_check("db.rbac_service_role")]
    )

    assert state["seeded"] == 1
    assert "role_permissions" in seen[0]
    assert "ON CONFLICT DO NOTHING" in seen[0]
    assert report.results[0].status == "pass"


def test_the_seed_migration_ships_with_this_install() -> None:
    sql = db_checks._migration_sql(db_checks.SERVICE_ROLE_MIGRATION)
    assert "INSERT INTO role_permissions" in sql


def test_an_unknown_migration_name_raises_rather_than_seeding_nothing() -> None:
    with pytest.raises(FileNotFoundError):
        db_checks._migration_sql("999_not_a_migration.sql")


# ── db.rls_coverage ──────────────────────────────────────────────────────────


def test_full_rls_coverage_passes() -> None:
    ctx = make_ctx(db_factory=fake_db([]))
    result = _run("db.rls_coverage", ctx)
    assert result.status == "pass"


def test_bare_tenant_tables_fail_by_name_and_are_repairable() -> None:
    ctx = make_ctx(db_factory=fake_db([("user_accounts",), ("face_identities",)]))
    result = _run("db.rls_coverage", ctx)
    assert result.status == "fail"
    assert result.fixable is True
    assert "user_accounts" in result.detail and "face_identities" in result.detail
    assert db_checks.RLS_BACKSTOP_MIGRATION in result.detail


def test_an_unreadable_catalog_is_a_failure_not_a_crash() -> None:
    ctx = make_ctx(db_factory=fake_db([("x",)], error=RuntimeError("permission denied")))
    result = _run("db.rls_coverage", ctx)
    assert result.status == "fail"
    assert "RuntimeError" in result.detail


def test_the_rls_fix_executes_migration_120s_own_sql(monkeypatch) -> None:
    from robothor.doctor.runner import run_sync

    # First probe: one bare table. After the fix, the re-run sees none.
    factory = fake_db([("user_accounts",)])
    seen: list[str] = []
    real = db_checks._migration_sql

    def _spy(name: str) -> str:
        sql = real(name)
        seen.append(sql)
        return sql

    monkeypatch.setattr(db_checks, "_migration_sql", _spy)
    report = run_sync(make_ctx(fix=True, db_factory=factory), checks=[_check("db.rls_coverage")])

    assert len(seen) == 1
    assert "CREATE POLICY tenant_isolation" in seen[0]
    assert "FORCE ROW LEVEL SECURITY" in seen[0]
    assert report.results[0].status == "pass"


def test_the_backstop_migration_ships_with_this_install() -> None:
    sql = db_checks._migration_sql(db_checks.RLS_BACKSTOP_MIGRATION)
    assert "tenant_isolation" in sql


# ── db.session_settings ──────────────────────────────────────────────────────
#
# The connection factory sets the tenant binding and the vector-scan mode once
# per pooled connection and trusts the session to keep them. A transaction-mode
# pooler hands each transaction to whichever server connection is free, so
# that trust is misplaced there; this check is how an operator finds out.


def _session_ctx(monkeypatch, rows):
    monkeypatch.setattr(db_checks, "_session_probe_token", lambda: "probe-token")
    factory = fake_db(rows)
    return make_ctx(db_factory=factory), factory


def test_session_settings_pass_when_they_survive_every_transaction(monkeypatch) -> None:
    rows = [(41, "probe-token")] + [(41, "probe-token")] * db_checks.SESSION_PROBE_ROUNDS
    ctx, factory = _session_ctx(monkeypatch, rows)
    result = _run("db.session_settings", ctx)
    assert result.status == "pass", result.detail
    # Each read must sit in its own transaction, or the probe proves nothing.
    assert factory.connection.commits >= db_checks.SESSION_PROBE_ROUNDS


def test_a_setting_lost_between_transactions_fails_and_names_the_pooler(monkeypatch) -> None:
    rows = [(41, "probe-token"), (41, "probe-token"), (41, "")] + [
        (41, "probe-token")
    ] * db_checks.SESSION_PROBE_ROUNDS
    ctx, _ = _session_ctx(monkeypatch, rows)
    result = _run("db.session_settings", ctx)
    assert result.status == "fail"
    assert "transaction-mode pooler" in result.detail
    assert "docs/deployment.md" in result.detail


def test_a_different_server_process_fails_even_when_the_value_matches(monkeypatch) -> None:
    rows = [(41, "probe-token"), (42, "probe-token")] + [
        (41, "probe-token")
    ] * db_checks.SESSION_PROBE_ROUNDS
    ctx, _ = _session_ctx(monkeypatch, rows)
    result = _run("db.session_settings", ctx)
    assert result.status == "fail"
    assert "transaction-mode pooler" in result.detail


def test_session_settings_skip_when_the_database_is_unreachable(monkeypatch) -> None:
    monkeypatch.setattr(db_checks, "_session_probe_token", lambda: "probe-token")
    ctx = make_ctx(db_factory=fake_db(error=RuntimeError("password=hunter2")))
    result = _run("db.session_settings", ctx)
    assert result.status == "skip"
    assert "hunter2" not in result.detail


def test_session_settings_is_a_required_database_check() -> None:
    """A tenant binding that can belong to another tenant is a data boundary."""
    check = _check("db.session_settings")
    assert check.category == "database"
    assert check.severity == "required"


def test_an_unadopted_baseline_alone_fails_and_names_adoption(monkeypatch) -> None:
    _status_rows(
        monkeypatch,
        [
            {"migration_id": "001_init", "status": "baseline-unadopted"},
            {"migration_id": "002", "status": "applied"},
        ],
    )
    result = _run("db.migrations", make_ctx())
    assert result.status == "fail"
    assert result.fixable is False
    assert "001_init" in result.detail
    assert "--adopt-baseline" in result.detail


def test_an_unadopted_baseline_beside_pending_is_not_offered_as_fixable(monkeypatch) -> None:
    _status_rows(
        monkeypatch,
        [
            {"migration_id": "001_init", "status": "baseline-unadopted"},
            {"migration_id": "114", "status": "pending"},
        ],
    )
    result = _run("db.migrations", make_ctx())
    assert result.status == "fail"
    assert result.fixable is False
    assert "--adopt-baseline" in result.detail
    assert "doctor --fix" not in result.detail
