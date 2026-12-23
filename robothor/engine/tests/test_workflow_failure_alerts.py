"""Consecutive-failure gating and cooldown for cron workflow failure alerts.

A single transient cron workflow failure logs as warning (and writes the CRM
notification row) without paging Telegram critical. Only >=3 consecutive
failures of the same workflow escalate to a plain-English critical page,
subject to a 6-hour cooldown. Any completed run resets the streak.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from robothor.engine.models import RunStatus, WorkflowRun
from robothor.engine.workflow import WorkflowEngine


def _engine() -> WorkflowEngine:
    cfg = SimpleNamespace(tenant_id="default", manifest_dir=None, workspace=Path("workspace"))
    return WorkflowEngine(cfg, MagicMock())  # type: ignore[arg-type]


def _failed_run(
    workflow_id: str = "email-pipeline", error: str = "provider timeout"
) -> WorkflowRun:
    return WorkflowRun(
        workflow_id=workflow_id,
        tenant_id="default",
        trigger_type="cron",
        status=RunStatus.FAILED,
        error_message=error,
    )


def test_single_transient_failure_logs_warning_and_does_not_page_critical(monkeypatch, caplog):
    engine = _engine()
    spawned: list = []

    def fake_spawn(coro, *, name: str = ""):
        spawned.append((coro, name))
        coro.close()

    monkeypatch.setattr(
        "robothor.engine.task_registry.get_task_registry",
        lambda: SimpleNamespace(spawn=fake_spawn),
    )
    monkeypatch.setattr("robothor.crm.dal.send_notification", lambda **kw: "notif-1")

    with caplog.at_level(logging.WARNING, logger="robothor.engine.workflow"):
        engine._notify_run_failure(_failed_run())

    assert spawned == [], "a single transient workflow failure must not page Telegram critical"
    assert any("email-pipeline" in r.message for r in caplog.records)


def test_escalates_to_plain_english_critical_on_third_consecutive_failure(monkeypatch):
    engine = _engine()
    captured: list[tuple[tuple, dict]] = []

    def fake_alert(*args, **kwargs):
        captured.append((args, kwargs))
        return "coro-placeholder"

    def fake_spawn(coro, *, name: str = ""):
        pass

    monkeypatch.setattr("robothor.engine.alerts.alert", fake_alert)
    monkeypatch.setattr(
        "robothor.engine.task_registry.get_task_registry",
        lambda: SimpleNamespace(spawn=fake_spawn),
    )
    monkeypatch.setattr("robothor.crm.dal.send_notification", lambda **kw: "notif-1")

    engine._notify_run_failure(_failed_run(error="blip 1"))
    engine._notify_run_failure(_failed_run(error="blip 2"))
    assert captured == [], "fewer than 3 consecutive failures must not page critical"

    engine._notify_run_failure(_failed_run(error="persistent outage"))
    assert len(captured) == 1
    args, kwargs = captured[0]
    level, title, body = args
    assert level == "critical"
    assert "email-pipeline" in title
    assert "3" in body
    assert "persistent outage" in body
    assert "impact" in body.lower() or "next step" in body.lower()
    assert kwargs.get("alert_id") == "workflow-failure:email-pipeline"
    assert kwargs.get("kind") == "workflow_failure"


def test_critical_page_respects_six_hour_cooldown(monkeypatch):
    engine = _engine()
    captured: list = []
    clock = {"t": 1000.0}

    monkeypatch.setattr("robothor.engine.workflow.time.monotonic", lambda: clock["t"])
    monkeypatch.setattr(
        "robothor.engine.alerts.alert",
        lambda *args, **kwargs: captured.append((args, kwargs)) or None,
    )
    monkeypatch.setattr(
        "robothor.engine.task_registry.get_task_registry",
        lambda: SimpleNamespace(spawn=lambda coro, name="": None),
    )
    monkeypatch.setattr("robothor.crm.dal.send_notification", lambda **kw: "notif-1")

    for _ in range(3):
        engine._notify_run_failure(_failed_run())
    assert len(captured) == 1

    # 4th failure 1 hour later: inside 6h cooldown -> suppressed
    clock["t"] += 3600.0
    engine._notify_run_failure(_failed_run())
    assert len(captured) == 1

    # 5th failure 6h+ later: cooldown expired -> pages again
    clock["t"] += 6 * 3600.0 + 1.0
    engine._notify_run_failure(_failed_run())
    assert len(captured) == 2


def test_completed_run_resets_consecutive_failure_streak(monkeypatch):
    engine = _engine()
    captured: list = []

    monkeypatch.setattr(
        "robothor.engine.alerts.alert",
        lambda *args, **kwargs: captured.append((args, kwargs)) or None,
    )
    monkeypatch.setattr(
        "robothor.engine.task_registry.get_task_registry",
        lambda: SimpleNamespace(spawn=lambda coro, name="": None),
    )
    monkeypatch.setattr("robothor.crm.dal.send_notification", lambda **kw: "notif-1")

    engine._notify_run_failure(_failed_run())
    engine._notify_run_failure(_failed_run())
    engine._record_run_success("email-pipeline")

    # Next 2 failures start fresh at 1 and 2 — still no critical page
    engine._notify_run_failure(_failed_run())
    engine._notify_run_failure(_failed_run())
    assert captured == []

    # 3rd failure after reset escalates
    engine._notify_run_failure(_failed_run())
    assert len(captured) == 1


def test_failure_streaks_and_cooldowns_are_tenant_scoped(monkeypatch):
    engine = _engine()
    captured: list[tuple[tuple, dict]] = []

    monkeypatch.setattr(
        "robothor.engine.alerts.alert",
        lambda *args, **kwargs: captured.append((args, kwargs)) or None,
    )
    monkeypatch.setattr(
        "robothor.engine.task_registry.get_task_registry",
        lambda: SimpleNamespace(spawn=lambda coro, name="": None),
    )
    monkeypatch.setattr("robothor.crm.dal.send_notification", lambda **kw: "notif-1")

    def run_for(tenant_id: str) -> WorkflowRun:
        return WorkflowRun(
            workflow_id="shared-pipeline",
            tenant_id=tenant_id,
            trigger_type="cron",
            status=RunStatus.FAILED,
            error_message="boom",
        )

    # 2 failures in tenant-a + 2 failures in tenant-b must NOT combine to 3.
    engine._notify_run_failure(run_for("tenant-a"))
    engine._notify_run_failure(run_for("tenant-a"))
    engine._notify_run_failure(run_for("tenant-b"))
    engine._notify_run_failure(run_for("tenant-b"))
    assert captured == []

    # 3rd failure in tenant-a escalates only tenant-a; tenant-b can still escalate independently.
    engine._notify_run_failure(run_for("tenant-a"))
    assert len(captured) == 1
    assert captured[0][1]["tenant_id"] == "tenant-a"

    engine._notify_run_failure(run_for("tenant-b"))
    assert len(captured) == 2
    assert captured[1][1]["tenant_id"] == "tenant-b"


def test_manual_run_success_does_not_reset_cron_failure_streak(monkeypatch):
    engine = _engine()
    captured: list = []

    monkeypatch.setattr(
        "robothor.engine.alerts.alert",
        lambda *args, **kwargs: captured.append((args, kwargs)) or None,
    )
    monkeypatch.setattr(
        "robothor.engine.task_registry.get_task_registry",
        lambda: SimpleNamespace(spawn=lambda coro, name="": None),
    )
    monkeypatch.setattr("robothor.crm.dal.send_notification", lambda **kw: "notif-1")

    engine._notify_run_failure(_failed_run())
    engine._notify_run_failure(_failed_run())
    # Ad-hoc manual run completes — must NOT wipe the broken cron's failure streak.
    engine._record_run_success("email-pipeline", tenant_id="default", trigger_type="manual")

    engine._notify_run_failure(_failed_run())
    assert len(captured) == 1, "manual success must not clear a cron failure streak"
