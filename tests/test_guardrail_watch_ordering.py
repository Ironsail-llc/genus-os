"""robothor-guardrail-watch must not go dark the same way it did on
2026-08-16.

Two bugs, one incident:

1. The unit had neither `After=postgresql.service`/`Wants=postgresql.service`
   nor `OnFailure=robothor-alert@%n.service` — every backup unit carries
   both. Its `Persistent=true` timer fired at boot before postgres was up.
2. In `scripts/guardrail_watch.py`'s `main()`, the DB-dependent section
   (guardrail events + run outcomes, `get_connection()`) ran FIRST. When it
   raised, the drift checks (drop-in + host-script drift) — which need no
   database at all — never ran. The drift watchdog was undetectably down:
   no exception reached anyone, no partial report, nothing.

This file pins the unit-file fix and proves the DB-free checks now run
first and survive a database outage with a non-zero exit and a clear
message, instead of a silent skip.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "guardrail_watch", REPO_ROOT / "scripts" / "guardrail_watch.py"
)
gw = importlib.util.module_from_spec(_spec)
assert _spec is not None and _spec.loader is not None
_spec.loader.exec_module(gw)

SERVICE = REPO_ROOT / "infra" / "systemd" / "robothor-guardrail-watch.service"
TIMER = REPO_ROOT / "infra" / "systemd" / "robothor-guardrail-watch.timer"


def _stub_sibling_checks(monkeypatch: "pytest.MonkeyPatch", gw) -> None:
    """Default every check `main()` calls to a safe pass, matching each
    check's real signature, so a test driving `main()` for the DB-outage
    ordering does not also run its siblings for real. `check_instance_doctor`
    hits the live box, `check_slos` shells out to `scripts/slo_probe.sh
    --report` (a readdir over the live backup volume, a volume probe and a
    `systemctl show` of the live units), and `send_telegram` has real
    credentials on it — a test that forgets to stub any of them does not just
    fail loud, it pages the operator, shells out to instance_doctor.sh, or
    measures this morning's backup state. Call this first, then override
    whichever check this test actually targets.
    """
    monkeypatch.setattr(gw, "check_flag_truth", lambda **kw: True)
    monkeypatch.setattr(gw, "check_instance_doctor", lambda script=None: True)
    monkeypatch.setattr(gw, "check_slos", lambda: [])
    monkeypatch.setattr(gw, "send_telegram", lambda text: False)


@pytest.fixture(autouse=True)
def _pin_the_slo_marker_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`main()` stamps ``${ROBOTHOR_SLO_STATE_DIR}/last-guardrail-watch`` when
    it finishes; scripts/slo_probe.sh reads it after a reboot to decide whether
    S8 pages. Unpinned, these tests would write a FRESH marker into the live
    /var/lib/robothor/slo-state and vouch for a report that never ran."""
    monkeypatch.setenv("ROBOTHOR_SLO_STATE_DIR", str(tmp_path / "slo-state"))


@pytest.fixture(autouse=True)
def _the_real_slo_probe_never_runs(monkeypatch: "pytest.MonkeyPatch", tmp_path: Path):
    """Sentinel, not trust: point `gw.SLO_PROBE` at a stand-in that records
    every invocation, and fail the test if anything ran it.

    `check_slos()` runs `bash scripts/slo_probe.sh --report` as a subprocess.
    Nothing in this file wants that: it walks the live backup volume, runs the
    volume probe and asks `systemctl show` about the live units, so every test
    here silently depended on how the operator's box happened to be this
    morning — and a probe with a dropped USB device blocks in readdir. A stub
    that is asserted, rather than a stub that is assumed.
    """
    ran = tmp_path / "slo-probe-ran.txt"
    stand_in = tmp_path / "fake-slo-probe.sh"
    stand_in.write_text(f'#!/usr/bin/env bash\necho ran >> "{ran}"\nexit 0\n')
    stand_in.chmod(0o755)
    monkeypatch.setattr(gw, "SLO_PROBE", stand_in)
    yield
    assert not ran.exists(), (
        "this test ran the real SLO probe against the live box — call "
        "_stub_sibling_checks(monkeypatch, gw) before driving main()"
    )


class TestRepoUnitOrdersAfterPostgresAndPages:
    """The live unit had no repo mirror at all until this PR."""

    def test_service_unit_has_a_repo_mirror(self) -> None:
        assert SERVICE.exists(), (
            "robothor-guardrail-watch.service has no repo copy — the live unit "
            "was the only copy and its missing After=/OnFailure= drifted "
            "invisibly for who knows how long"
        )

    def test_service_waits_for_postgres(self) -> None:
        body = SERVICE.read_text()
        assert "After=postgresql.service" in body, (
            "no After=postgresql.service: a Persistent=true timer can fire at "
            "boot before postgres is up, exactly like 2026-08-16"
        )
        assert "Wants=postgresql.service" in body

    def test_service_does_not_page_on_failure(self) -> None:
        directives = [
            line.strip()
            for line in SERVICE.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith(("#", ";"))
        ]
        assert not any(line.startswith("OnFailure=") for line in directives), (
            "robothor-guardrail-watch is an advisory report unit and must not "
            "page Telegram via OnFailure="
        )

    def test_service_runs_guardrail_watch_script(self) -> None:
        body = SERVICE.read_text()
        assert "scripts/guardrail_watch.py" in body

    def test_timer_has_a_repo_mirror_and_is_persistent(self) -> None:
        assert TIMER.exists(), "robothor-guardrail-watch.timer has no repo copy"
        body = TIMER.read_text()
        assert "Persistent=true" in body
        assert "OnCalendar" in body


class TestDBFreeChecksSurviveADatabaseOutage:
    """The bug: get_connection() raising took the drift checks down with it."""

    @staticmethod
    def _raising_get_connection(autocommit: bool = False):
        raise RuntimeError("connection to server failed: postgres is not up yet")

    def test_drift_checks_still_run_when_the_db_is_down(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _stub_sibling_checks(monkeypatch, gw)

        calls: list[str] = []
        monkeypatch.setattr(
            gw,
            "check_dropin_drift",
            lambda: (calls.append("dropin"), print("SENTINEL-DROPIN-OK"))[1],
        )
        monkeypatch.setattr(
            gw,
            "check_host_script_drift",
            lambda pairs=None: (calls.append("host_script"), print("SENTINEL-HOST-OK"))[1],
        )
        monkeypatch.setattr(
            "robothor.db.connection.get_connection", self._raising_get_connection
        )

        exit_code = gw.main()

        assert set(calls) == {"dropin", "host_script"}, (
            "the DB-free drift checks must run even though the DB section "
            "fails — that is exactly what the bug prevented"
        )
        out = capsys.readouterr().out
        assert "SENTINEL-DROPIN-OK" in out
        assert "SENTINEL-HOST-OK" in out
        assert exit_code != 0, (
            "a DB outage must exit non-zero so systemd marks the run failed "
            "and OnFailure pages — swallowing it silently is the bug"
        )

    def test_drift_results_are_reported_before_the_db_failure_notice(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Ordering, not just presence: a partial report only works if the
        DB-free section's output reaches the report before the DB section
        can abort the run."""
        _stub_sibling_checks(monkeypatch, gw)
        monkeypatch.setattr(gw, "check_dropin_drift", lambda: print("SENTINEL-DROPIN-OK"))
        monkeypatch.setattr(
            gw, "check_host_script_drift", lambda pairs=None: print("SENTINEL-HOST-OK")
        )
        monkeypatch.setattr(
            "robothor.db.connection.get_connection", self._raising_get_connection
        )

        gw.main()

        out = capsys.readouterr().out
        assert "SENTINEL-DROPIN-OK" in out and "DATABASE" in out
        assert out.index("SENTINEL-DROPIN-OK") < out.index("DATABASE"), (
            "the drift results must be printed before the DB-failure notice, "
            "not swallowed by it"
        )

    def test_report_says_clearly_that_it_is_partial(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _stub_sibling_checks(monkeypatch, gw)
        monkeypatch.setattr(gw, "check_dropin_drift", lambda: None)
        monkeypatch.setattr(gw, "check_host_script_drift", lambda pairs=None: None)
        monkeypatch.setattr(
            "robothor.db.connection.get_connection", self._raising_get_connection
        )

        gw.main()

        out = capsys.readouterr().out
        assert "postgres is not up yet" in out, "the actual DB error must be visible"
        assert "partial" in out.lower(), (
            "silent skip vs partial report is the whole point of this fix — "
            "the report must say which one this run is"
        )


class TestGuardrailWatchNeverPagesTelegram:
    """Advisory soak/drift/stale-goal/vacuous-memory findings log to journal only."""

    def test_soak_deadlines_never_send_telegram(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        sent: list[str] = []
        monkeypatch.setattr(gw, "send_telegram", lambda text: sent.append(text) or True)
        monkeypatch.setattr(
            gw,
            "load_manifest",
            lambda: [
                {
                    "name": "ROBOTHOR_EXAMPLE_MODE",
                    "mode": "observe",
                    "planned_promotion": "2020-01-01",
                    "owner": "ops",
                }
            ],
        )

        gw.check_soak_deadlines()

        out = capsys.readouterr().out
        assert "FLAG SOAK OVERDUE" in out
        assert sent == [], f"soak deadline nag must never page Telegram: {sent}"

    def test_stale_goals_never_send_telegram(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import datetime as dt

        sent: list[str] = []
        monkeypatch.setattr(gw, "send_telegram", lambda text: sent.append(text) or True)

        class _Cur:
            def execute(self, sql: str, params: object = None) -> None:
                pass

            def fetchall(self) -> list[tuple[object, ...]]:
                return [("Old goal", "agent:main", "REVIEW", dt.date(2020, 1, 1))]

        class _Conn:
            def cursor(self) -> _Cur:
                return _Cur()

            def __enter__(self) -> _Conn:
                return self

            def __exit__(self, *a: object) -> bool:
                return False

        monkeypatch.setattr("robothor.db.connection.get_connection", lambda: _Conn())

        gw.check_stale_goals()

        out = capsys.readouterr().out
        assert "STALE SESSION GOALS" in out
        assert sent == [], f"stale goals must never page Telegram: {sent}"

    def test_vacuous_memory_scoping_never_sends_telegram(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        sent: list[str] = []
        monkeypatch.setattr(gw, "send_telegram", lambda text: sent.append(text) or True)

        rows = iter([(2,), (100, 0)])

        class _Cur:
            def execute(self, sql: str, params: object = None) -> None:
                pass

            def fetchone(self) -> tuple[int, ...]:
                return next(rows)

        class _Conn:
            def cursor(self) -> _Cur:
                return _Cur()

            def __enter__(self) -> _Conn:
                return self

            def __exit__(self, *a: object) -> bool:
                return False

        monkeypatch.setattr("robothor.db.connection.get_connection", lambda: _Conn())

        gw.check_memory_scoping_is_not_vacuous()

        out = capsys.readouterr().out
        assert "MEMORY SCOPING IS VACUOUS" in out
        assert sent == [], f"vacuous memory scoping must never page Telegram: {sent}"

    def test_main_exits_zero_on_advisory_findings(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _stub_sibling_checks(monkeypatch, gw)
        monkeypatch.setattr(gw, "check_soak_deadlines", lambda: None)
        monkeypatch.setattr(gw, "check_dropin_drift", lambda: None)
        monkeypatch.setattr(gw, "check_host_script_drift", lambda pairs=None: None)
        monkeypatch.setattr(gw, "_run_db_dependent_checks", lambda slos=None: None)
        monkeypatch.setattr(gw, "check_flag_truth", lambda **kw: False)
        monkeypatch.setattr(gw, "check_instance_doctor", lambda script=None: False)
        monkeypatch.setattr(gw, "check_instance_manifests", lambda **kw: False)

        assert gw.main() == 0
        capsys.readouterr()
