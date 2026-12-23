"""The engine runs in the module that everybody else imports.

The image, the chart and the systemd unit start it with ``python -m
robothor.engine.daemon``. Python runs such a file as ``__main__``, and whoever
imports ``robothor.engine.daemon`` gets a second copy of it, whose
``_ACTIVE_SCHEDULER`` nobody ever sets. The chat's tools looked there and found no
scheduler: another time for a workflow was refused, and an edit left its old one.
"""

from __future__ import annotations

import runpy
from typing import TYPE_CHECKING, Any

import pytest

from robothor.engine import daemon
from robothor.engine.tests import test_cold_start as cold_start
from robothor.engine.tests.test_admin_workflows import running
from robothor.engine.tests.test_cold_start import fleet, harness  # noqa: F401 - fixtures
from robothor.engine.tests.test_operator_access import (  # noqa: F401 - fixtures
    HERE,
    call,
    records,
)
from robothor.engine.tests.test_workflow_control_tools import (  # noqa: F401 - fixtures
    REPORT,
    alice,
    audit,
    row_security,
)
from robothor.engine.tests.test_workflow_text_tools import _edit, _text

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Coroutine, Iterator
    from pathlib import Path

    from robothor.engine.scheduler import CronScheduler


@pytest.fixture
def main(monkeypatch: pytest.MonkeyPatch) -> Iterator[Coroutine[Any, Any, int]]:
    """What ``python -m robothor.engine.daemon`` gives ``asyncio.run``: ``main()``, not begun."""
    given: list[Coroutine[Any, Any, int]] = []

    def run(coroutine: Coroutine[Any, Any, int]) -> None:
        given.append(coroutine)
        raise SystemExit

    monkeypatch.setattr("asyncio.run", run)
    with pytest.raises(SystemExit):
        runpy.run_module("robothor.engine.daemon", run_name="__main__", alter_sys=True)
    [coroutine] = given
    yield coroutine
    coroutine.close()


@pytest.fixture
async def cron(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[CronScheduler]:
    """A scheduler with a workflow that runs every day at six."""
    started = await running(tmp_path / "engine", HERE)
    monkeypatch.setattr("robothor.engine.workflow_registry._engine", started.workflow_engine)
    monkeypatch.setattr(started, "start", cold_start._forever)
    yield started
    started.scheduler.shutdown(wait=False)


def test_it_runs_in_the_module_that_is_imported(main):
    assert main.cr_frame.f_globals["__name__"] == "robothor.engine.daemon"


async def test_an_edit_in_the_chat_moves_the_job(
    main,
    harness,  # noqa: F811
    cron,
    alice,  # noqa: F811
    monkeypatch,
):
    assert main.cr_frame.f_globals is vars(daemon), "or a whole engine would start here"
    monkeypatch.setattr(daemon, "CronScheduler", lambda *args, **kwargs: cron)
    with pytest.raises(cold_start._ReachedReady):
        await main
    await cold_start._cancel_leftovers()

    said = await _edit(alice, _text().replace("0 6 * * *", "30 7 * * *"))

    assert "error" not in said
    job = cron.scheduler.get_job(f"workflow:{REPORT}")
    assert f"{job.next_run_time:%H:%M}" == "07:30"
