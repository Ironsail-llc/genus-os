"""Tests for the failure-mode detectors (robothor/engine/detectors.py).

The detectors are read-only observers that fire Telegram alerts. Tests
cover: dedup behavior, env kill-switch, and the alerting logic paired with
mocked-out DB queries.
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pytest

from robothor.engine import detectors


@pytest.fixture(autouse=True)
def _clear_dedup():
    detectors._dedup.clear()
    yield
    detectors._dedup.clear()


class TestShouldFire:
    def test_first_fire_returns_true(self) -> None:
        assert detectors._should_fire("abc") is True

    def test_same_fingerprint_within_ttl_suppressed(self) -> None:
        detectors._should_fire("abc")
        assert detectors._should_fire("abc") is False

    def test_different_fingerprints_independent(self) -> None:
        detectors._should_fire("a")
        assert detectors._should_fire("b") is True

    def test_after_ttl_expiry_fires_again(self) -> None:
        detectors._should_fire("x")
        # Fast-forward the recorded time past the TTL
        detectors._dedup["x"] = time.time() - detectors._DEDUP_TTL_SECONDS - 1
        assert detectors._should_fire("x") is True


class TestEnvKillSwitch:
    @pytest.mark.asyncio
    async def test_env_disable_short_circuits_all(self, monkeypatch) -> None:
        monkeypatch.setenv("ROBOTHOR_DETECTORS_ENABLED", "0")
        assert detectors.detectors_enabled() is False
        # With the kill switch on, no detector should call alert() or query
        with patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert:
            assert await detectors.repeat_error_detector() == 0
            assert await detectors.tool_degradation_detector() == 0
            assert await detectors.runaway_burn_detector() == 0
            assert await detectors.zombie_runner_detector() == 0
            mock_alert.assert_not_called()


class TestRepeatErrorDetector:
    @pytest.mark.asyncio
    async def test_fires_on_cluster_above_threshold(self) -> None:
        patterns = {
            "patterns": [
                {
                    "agent_id": "main",
                    "error_type": "timeout",
                    "count": 5,
                    "last_occurrence": "2026-04-23T00:00:00",
                    "sample_messages": ["some error msg"],
                },
                {
                    "agent_id": "crm-enrichment",
                    "error_type": "other",
                    "count": 1,  # below threshold=3
                },
            ]
        }
        with (
            patch(
                "robothor.engine.analytics.get_failure_patterns",
                return_value=patterns,
            ),
            patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert,
        ):
            fired = await detectors.repeat_error_detector()
        assert fired == 1
        mock_alert.assert_awaited_once()
        (level, title, body) = mock_alert.await_args.args
        assert level == "warning"
        assert "main" in title
        assert "timeout" in body

    @pytest.mark.asyncio
    async def test_dedup_suppresses_repeat_alerts(self) -> None:
        patterns = {
            "patterns": [
                {
                    "agent_id": "main",
                    "error_type": "timeout",
                    "count": 5,
                    "sample_messages": ["x"],
                },
            ]
        }
        with (
            patch(
                "robothor.engine.analytics.get_failure_patterns",
                return_value=patterns,
            ),
            patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert,
        ):
            # First call fires
            assert await detectors.repeat_error_detector() == 1
            # Second call within TTL is deduped
            assert await detectors.repeat_error_detector() == 0
        assert mock_alert.await_count == 1


class TestToolDegradationDetector:
    @pytest.mark.asyncio
    async def test_fires_on_volume_threshold(self) -> None:
        flagged = [
            {
                "tool_name": "log_interaction",
                "total": 8,
                "failures": 7,
                "failure_rate": 0.875,
            },
        ]
        with (
            patch(
                "robothor.engine.detectors.check_tool_degradation",
                return_value=flagged,
            ),
            patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert,
        ):
            fired = await detectors.tool_degradation_detector()
        assert fired == 1
        mock_alert.assert_awaited_once()
        assert "log_interaction" in mock_alert.await_args.args[1]

    @pytest.mark.asyncio
    async def test_vision_tools_suppressed_when_vision_disabled(
        self, tmp_path, monkeypatch
    ) -> None:
        """No alerts for tools whose backing service is administratively off.

        The vision service persists its mode to <state_dir>/vision_mode.txt;
        'disabled' means the operator turned it off on purpose (thermal), so
        paging about who_is_here failing 5/5 is noise the operator cannot act
        on. Non-vision tools must still fire.
        """
        monkeypatch.setenv("ROBOTHOR_MEMORY_DIR", str(tmp_path))
        monkeypatch.delenv("STATE_DIR", raising=False)
        (tmp_path / "vision_mode.txt").write_text("disabled\n")

        flagged = [
            {"tool_name": "who_is_here", "total": 5, "failures": 5, "failure_rate": 1.0},
            {"tool_name": "look", "total": 6, "failures": 6, "failure_rate": 1.0},
            {"tool_name": "read_file", "total": 63, "failures": 40, "failure_rate": 0.635},
        ]
        with (
            patch("robothor.engine.detectors.check_tool_degradation", return_value=flagged),
            patch("robothor.engine.alerts.alert", new=AsyncMock(return_value=True)) as mock_alert,
        ):
            fired = await detectors.tool_degradation_detector()

        assert fired == 1, "only the non-vision tool should alert"
        mock_alert.assert_awaited_once()
        assert "read_file" in mock_alert.await_args.args[1]

    @pytest.mark.asyncio
    async def test_vision_tools_fire_when_vision_not_disabled(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("ROBOTHOR_MEMORY_DIR", str(tmp_path))
        monkeypatch.delenv("STATE_DIR", raising=False)
        (tmp_path / "vision_mode.txt").write_text("armed")

        flagged = [
            {"tool_name": "who_is_here", "total": 5, "failures": 5, "failure_rate": 1.0},
        ]
        with (
            patch("robothor.engine.detectors.check_tool_degradation", return_value=flagged),
            patch("robothor.engine.alerts.alert", new=AsyncMock(return_value=True)) as mock_alert,
        ):
            fired = await detectors.tool_degradation_detector()

        assert fired == 1
        mock_alert.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_vision_tools_fire_when_mode_file_absent(self, tmp_path, monkeypatch) -> None:
        """No mode file = service state unknown = do not suppress."""
        monkeypatch.setenv("ROBOTHOR_MEMORY_DIR", str(tmp_path))
        monkeypatch.delenv("STATE_DIR", raising=False)

        flagged = [
            {"tool_name": "who_is_here", "total": 5, "failures": 5, "failure_rate": 1.0},
        ]
        with (
            patch("robothor.engine.detectors.check_tool_degradation", return_value=flagged),
            patch("robothor.engine.alerts.alert", new=AsyncMock(return_value=True)) as mock_alert,
        ):
            fired = await detectors.tool_degradation_detector()

        assert fired == 1
        mock_alert.assert_awaited_once()


class TestFailedDeliveryLogsWarning:
    """alert() returning False must not vanish — detectors log a warning."""

    @pytest.mark.asyncio
    async def test_tool_degradation_warns_when_alert_delivery_fails(self, caplog) -> None:
        import logging

        flagged = [
            {"tool_name": "read_file", "total": 20, "failures": 15, "failure_rate": 0.75},
        ]
        with (
            patch("robothor.engine.detectors.check_tool_degradation", return_value=flagged),
            patch("robothor.engine.alerts.alert", new=AsyncMock(return_value=False)),
            caplog.at_level(logging.WARNING, logger="robothor.engine.detectors"),
        ):
            fired = await detectors.tool_degradation_detector()

        assert fired == 1
        assert any("delivery failed" in rec.message.lower() for rec in caplog.records), (
            "a dropped alert must at least leave a warning in the journal"
        )

    @pytest.mark.asyncio
    async def test_repeat_error_warns_when_alert_delivery_fails(self, caplog) -> None:
        import logging

        patterns = {
            "patterns": [
                {"agent_id": "main", "error_type": "timeout", "count": 5},
            ]
        }
        with (
            patch("robothor.engine.analytics.get_failure_patterns", return_value=patterns),
            patch("robothor.engine.alerts.alert", new=AsyncMock(return_value=False)),
            caplog.at_level(logging.WARNING, logger="robothor.engine.detectors"),
        ):
            fired = await detectors.repeat_error_detector()

        assert fired == 1
        assert any("delivery failed" in rec.message.lower() for rec in caplog.records)


class TestRunawayBurnDetector:
    @pytest.mark.asyncio
    async def test_token_count_alerting_is_disabled(self) -> None:
        """Runaway token-count alerting is disabled (no token spam on local/cloud runs)."""
        hot = [
            {
                "id": "run-1",
                "agent_id": "main",
                "model_used": "claude-sonnet",
                "input_tokens": 600_000,
                "output_tokens": 50_000,
                "started_at": "2026-04-23T00:00:00",
                "elapsed_s": 300,
            },
        ]
        with (
            patch("robothor.engine.detectors.check_runaway_burn", return_value=hot),
            patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert,
        ):
            assert await detectors.runaway_burn_detector() == 0
        mock_alert.assert_not_awaited()


class TestZombieRunnerDetector:
    @pytest.mark.asyncio
    async def test_fires_for_zombie_runs(self) -> None:
        zombies = [
            {
                "id": "run-xyz",
                "agent_id": "buddy",
                "started_at": "2026-04-23T09:00:00",
                "age_s": 3600,
                "last_step_at": None,
            }
        ]
        with (
            patch("robothor.engine.detectors.check_zombie_runners", return_value=zombies),
            patch("robothor.engine.session_registry.active_run_ids", return_value=[]),
            patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert,
        ):
            assert await detectors.zombie_runner_detector() == 1
        mock_alert.assert_awaited_once()
        body = mock_alert.await_args.args[2]
        assert "run-xyz" in body
        assert "buddy" in body
        assert mock_alert.await_args.kwargs.get("kind") == "zombie_runner"
        assert mock_alert.await_args.kwargs.get("alert_id") == "zombie:run-xyz"

    @pytest.mark.asyncio
    async def test_active_in_process_run_is_not_flagged_as_zombie(self) -> None:
        """A live run actively executing a slow local LLM call is NOT a zombie."""
        zombies = [
            {
                "id": "run-live-local",
                "agent_id": "buddy",
                "started_at": "2026-04-23T09:00:00",
                "age_s": 1200,
                "last_step_at": None,
            }
        ]
        with (
            patch("robothor.engine.detectors.check_zombie_runners", return_value=zombies),
            patch(
                "robothor.engine.session_registry.active_run_ids", return_value=["run-live-local"]
            ),
            patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert,
        ):
            assert await detectors.zombie_runner_detector() == 0
        mock_alert.assert_not_awaited()

    def test_zombie_defaults_accommodate_long_local_model_calls(self) -> None:
        """Default stale/idle thresholds must not trip on a legitimate 10-minute local call."""
        import inspect

        sig = inspect.signature(detectors.check_zombie_runners)
        assert sig.parameters["stale_minutes"].default >= 30
        assert sig.parameters["step_idle_minutes"].default >= 15


# ── Shared scaffolding for the two SQL-exclusion test classes below ──────
#
# Both check_tool_degradation and check_tool_outage are exercised the same
# way: patch get_connection to return a fake connection/cursor, capture the
# executed (sql, params), and hand back a canned row set. One fake pair
# covers both — nothing about it is specific to either query.


class _FakeCur:
    def __init__(self, rows, sink):
        self._rows = rows
        self._sink = sink

    def execute(self, sql, params=None):
        self._sink.append((sql, params))

    def fetchall(self):
        return self._rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeConn:
    def __init__(self, rows, sink):
        self._rows = rows
        self._sink = sink

    def cursor(self, *a, **k):
        return _FakeCur(self._rows, self._sink)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestCheckToolDegradationExcludesSandboxDenials:
    """Sandbox refusals are the benchmark harness working as designed, not a
    broken tool: measured 2026-09-11 15:08, ``agent_tool_events`` in the last
    75 minutes showed ``create_task`` 10 ok / 14 failed, every failure's
    ``error_message`` = "benchmark sandbox: create_task writes are disabled"
    (robothor/engine/tools/handlers/crm.py:88). ``check_tool_degradation``
    counted every ``success = false`` row and paged "Tool degradation:
    create_task" for a tool that was never broken.
    """

    def test_the_sql_excludes_sandbox_denied_rows(self) -> None:
        sink: list = []
        conn = _FakeConn([], sink)
        with patch("robothor.db.connection.get_connection", return_value=conn):
            detectors.check_tool_degradation()

        sql, params = sink[0]
        assert "error_type" in sql and ("<>" in sql or "!=" in sql or "NOT IN" in sql.upper()), (
            "the SQL must filter agent_tool_events on error_type, or a tool "
            "correctly refused by the benchmark sandbox pages as broken"
        )
        assert "sandbox_denied" in params, (
            "the excluded error_type must be sandbox_denied — bound as a "
            "parameter, per this codebase's parameterized-query convention"
        )

    def test_a_tool_whose_only_failures_are_sandbox_denials_is_not_flagged(self) -> None:
        """The row the (fixed) SQL returns for create_task once sandbox_denied
        rows are excluded from both COUNT(*) and the failure SUM: the 10
        successful real calls still pass the WHERE clause and still produce
        a row (COUNT(*) FILTER(...) > 0 via the successes alone), but with
        zero failures — the 14 sandbox refusals are gone from the aggregate,
        not merely zeroed out in Python afterward."""
        sink: list = []
        rows = [{"tool_name": "create_task", "total": 10, "failures": 0}]
        conn = _FakeConn(rows, sink)
        with patch("robothor.db.connection.get_connection", return_value=conn):
            flagged = detectors.check_tool_degradation()

        assert flagged == [], "a tool with zero real failures must never be flagged"

    def test_a_tool_with_real_failures_alongside_sandbox_denials_still_flags(self) -> None:
        """Excluding sandbox denials must not blind the detector to a tool
        that is genuinely degraded in the same window."""
        sink: list = []
        rows = [{"tool_name": "write_file", "total": 10, "failures": 6}]
        conn = _FakeConn(rows, sink)
        with patch("robothor.db.connection.get_connection", return_value=conn):
            flagged = detectors.check_tool_degradation()

        assert len(flagged) == 1
        assert flagged[0]["tool_name"] == "write_file"



class TestCheckToolDegradationExcludesCorrectRefusals:
    """A refusal by a control working as designed is not a broken tool.

    Measured 2026-12-11 12:03 ET: ``agent_tool_events`` carried
    ``tool=read_file agent=main outcome=denied
    error_type=allowlist.per_task_whitelist`` — a forked run reaching for a
    tool its parent run had not granted it
    (``robothor/engine/tools/dispatch.py`` "Per-task tool whitelist (Rip 1)").
    ``check_tool_degradation`` counted those rows as failures and fired
    "Tool degradation: read_file" for a tool that had answered correctly in
    under 6 ms every single time.

    ``tool_call_log.py:98`` writes every refusal as ``<gate>.<gate_name>``, so
    the gate is the discriminator already sitting in the row. Every gate except
    ``runtime`` means a control worked as designed; ``runtime`` (a missing
    credential, socket, binary or path) IS degradation and stays counted.
    """

    @staticmethod
    def _flat(params):
        return [
            p
            for el in params
            for p in (list(el) if isinstance(el, (list, tuple, set, frozenset)) else [el])
        ]

    def test_the_sql_excludes_refusal_gates_and_uncertain_outcomes(self) -> None:
        sink: list = []
        with patch("robothor.db.connection.get_connection", return_value=_FakeConn([], sink)):
            detectors.check_tool_degradation()

        sql, params = sink[0]
        flat = self._flat(params)
        assert "split_part" in sql, (
            "the SQL must exclude refusals by gate prefix, not only by exact "
            "error_type: a refusal lands as '<gate>.<name>', so an exact match "
            "on the gate alone would never fire"
        )
        assert "allowlist" in flat and "policy" in flat, (
            "the allowlist and policy gates must be bound as parameters, per "
            "this codebase's parameterized-query convention"
        )
        assert "uncertain_outcome" in flat, (
            "an uncertain outcome is not evidence the tool is broken"
        )
        assert "runtime" not in flat, (
            "the runtime gate must STAY counted — a missing credential, socket, "
            "binary or path is real degradation and the operator needs to see it"
        )

    def test_a_tool_whose_only_failures_are_whitelist_denials_is_not_flagged(self) -> None:
        """What the fixed SQL returns for read_file once the whitelist denials
        drop out of both COUNT(*) and the failure SUM: the successful calls
        still produce a row, but with failures=0 neither the volume rule nor
        the rate rule can fire."""
        sink: list = []
        rows = [{"tool_name": "read_file", "total": 12, "failures": 0}]
        with patch("robothor.db.connection.get_connection", return_value=_FakeConn(rows, sink)):
            flagged = detectors.check_tool_degradation()

        assert flagged == [], (
            "read_file serving 12 calls with 0 real failures is not degraded, "
            "however many correct refusals it refused"
        )

    def test_a_tool_with_real_failures_alongside_refusals_still_flags(self) -> None:
        """The fence must not swallow a genuine outage: 9 real failures still
        clear min_failures=5 even while the gate filter is in the SQL."""
        sink: list = []
        rows = [{"tool_name": "gws_gmail_send", "total": 11, "failures": 9}]
        with patch("robothor.db.connection.get_connection", return_value=_FakeConn(rows, sink)):
            flagged = detectors.check_tool_degradation()

        assert [f["tool_name"] for f in flagged] == ["gws_gmail_send"]


def _the_outage_query(sink: list) -> tuple:
    """The recorded statement that reads ``agent_tool_events``."""
    matches = [entry for entry in sink if "FROM agent_tool_events" in entry[0]]
    assert len(matches) == 1, sink
    return matches[0]


class TestCheckToolOutageSeesBenchmarkRunsUnderRls:
    """Benchmark runs are written as the benchmark-sandbox tenant. With RLS on,
    a read bound to the production tenant cannot see those ``agent_runs`` rows,
    so the LEFT JOIN yields NULL, both benchmark-exclusion filters pass, and
    every sandbox event reads as a production outage. The outage query must
    widen to every tenant first, in the same transaction.
    """

    def test_the_widening_runs_on_the_same_connection_before_the_outage_query(self) -> None:
        sink: list = []
        conn = _FakeConn([], sink)
        with (
            patch("robothor.db.connection.get_connection", return_value=conn),
            patch("robothor.db.connection._rls_enabled", return_value=True),
        ):
            detectors.check_tool_outage()

        statements = [sql for sql, _ in sink]
        widen = [i for i, sql in enumerate(statements) if "set_config('app.tenant_id', ''" in sql]
        outage = [i for i, sql in enumerate(statements) if "FROM agent_tool_events" in sql]
        assert widen, "the outage query must widen RLS to every tenant first"
        assert outage and widen[0] < outage[0], statements

    def test_a_failed_widening_is_not_swallowed(self) -> None:
        """A detector that believes it sees every tenant and cannot would
        silently report sandbox events as outages again."""
        conn = _FakeConn([], [])
        with (
            patch("robothor.db.connection.get_connection", return_value=conn),
            patch(
                "robothor.db.connection.read_every_tenant_in_transaction",
                side_effect=RuntimeError("cannot widen"),
            ),
            pytest.raises(RuntimeError, match="cannot widen"),
        ):
            detectors.check_tool_outage()


class TestCheckToolOutageExcludesSandboxDenials:
    """Same false alarm as TestCheckToolDegradationExcludesSandboxDenials, but
    over check_tool_outage's 7-day window: a low-traffic tool whose only
    calls in the window are nightly benchmark-sandbox refusals would read as
    ~totally dead and escalate to a critical page, for a tool nothing is
    actually wrong with.
    """

    @pytest.mark.parametrize("rls_on", [False, True])
    def test_the_sql_excludes_sandbox_denied_rows(self, rls_on: bool) -> None:
        sink: list = []
        conn = _FakeConn([], sink)
        with (
            patch("robothor.db.connection.get_connection", return_value=conn),
            patch("robothor.db.connection._rls_enabled", return_value=rls_on),
        ):
            detectors.check_tool_outage()

        # With RLS on, the widening's set_config runs first, so pick the
        # outage query by what it reads rather than by position.
        sql, params = _the_outage_query(sink)
        assert "error_type" in sql and ("<>" in sql or "!=" in sql or "NOT IN" in sql.upper()), (
            "the SQL must filter agent_tool_events on error_type, or a tool "
            "correctly refused by the benchmark sandbox pages as a dead dependency"
        )
        assert "sandbox_denied" in params.values(), (
            "the excluded error_type must be sandbox_denied, bound as a named parameter"
        )

    def test_a_tool_whose_only_calls_are_sandbox_denials_is_not_an_outage(self) -> None:
        """Unlike the degradation case above, this tool has NO real calls at
        all in the window — every one of its rows is a sandbox refusal. Once
        those are excluded from the WHERE clause, GROUP BY tool_name has
        nothing left to group for this tool, so the (fixed) SQL returns no
        row whatsoever — not a row with total=0. A canned ``{"total": 0,
        ...}`` fixture would only prove check_tool_outage's own `total <= 0:
        continue` guard, not that the SQL excludes anything; an empty row
        set is what proves the exclusion."""
        sink: list = []
        conn = _FakeConn([], sink)
        with patch("robothor.db.connection.get_connection", return_value=conn):
            out = detectors.check_tool_outage()

        assert out == [], "a tool with zero real calls must never read as an outage"
