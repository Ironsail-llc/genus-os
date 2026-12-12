"""The daemon runs the CRM follow-up tick, which emits ``task.due``, every minute.

The tick itself (``resurface_due_followups``) is tested in
``robothor/crm/tests/test_task_due_event.py``. Here: the watchdog calls it for
the engine's own tenant, and like every other watchdog sweep it never raises.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

from robothor.engine import daemon


def test_the_sweep_runs_the_tick_for_its_tenant():
    with patch("robothor.crm.dal.resurface_due_followups", return_value=["task-1"]) as tick:
        assert asyncio.run(daemon._emit_due_tasks("test-tenant")) == 1
    tick.assert_called_once_with("test-tenant")


def test_a_failing_tick_never_raises():
    with patch("robothor.crm.dal.resurface_due_followups", side_effect=ConnectionError("down")):
        assert asyncio.run(daemon._emit_due_tasks("test-tenant")) == 0


def test_the_watchdog_tick_calls_it():
    """Grepped from source, as the other watchdog sweeps are: the tick is a long
    loop that needs a scheduler and a runner to enter."""
    src = Path(daemon.__file__).read_text(encoding="utf-8")
    assert "await _emit_due_tasks(config.tenant_id)" in src
