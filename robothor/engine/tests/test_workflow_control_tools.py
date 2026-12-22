"""The main agent pauses, resumes and reschedules a workflow for an owner or admin.

``pause_workflow``, ``resume_workflow`` and ``reschedule_workflow`` do what the
buttons on the page do. Held down here, with the calls the engine builds
(``test_operator_access.py``) and a real scheduler: what is in force afterwards,
under whose name, and that anybody else is refused and changes nothing.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from robothor.engine import operator_access, workflow_schedule
from robothor.engine.models import TriggerType
from robothor.engine.tests.test_admin_workflows import running
from robothor.engine.tests.test_operator_access import (  # noqa: F401 - fixtures
    ALICE,
    BOB,
    HERE,
    _web,
    call,
    records,
)
from robothor.engine.tools.handlers.workflow_control import HANDLERS
from robothor.engine.workflow_edits import WorkflowEdits
from robothor.engine.workflow_registry import get_workflow_engine, set_workflow_engine

if TYPE_CHECKING:
    from pathlib import Path

PAUSE, RESUME, RESCHEDULE = TOOLS = ("pause_workflow", "resume_workflow", "reschedule_workflow")
REPORT = "nightly-report"  # runs on a schedule
ORDERS = "order-flow"  # runs on events
LONDON = {"cron": "30 14 * * *", "timezone": "Europe/London"}


@pytest.fixture(autouse=True)
def audit(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The audit rows written, as the arguments of ``log_event``."""
    rows: list[dict[str, Any]] = []

    def log_event(event_type: str, action: str, **fields: Any) -> None:
        rows.append({"event_type": event_type, "action": action, **fields})

    writer = SimpleNamespace(submit=lambda fn, *args, **kwargs: fn(*args, **kwargs))
    monkeypatch.setattr("robothor.audit.logger.log_event", log_event)
    monkeypatch.setattr("robothor.engine.event_writer.get_event_writer", lambda: writer)
    return rows


@pytest.fixture(autouse=True)
async def live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, records: Any) -> Any:  # noqa: F811
    """The engine of this process, with three events waiting for ``order-flow``."""
    monkeypatch.setattr(
        "robothor.engine.workflow_control.waiting_events",
        lambda client, tenant, ids: {i: (3, 1_780_000_000.0) for i in ids if i == ORDERS},
    )
    monkeypatch.setattr("robothor.engine.workflow_waiting.counts", lambda tenant: {})
    cron = await running(tmp_path, HERE)
    monkeypatch.setattr("robothor.engine.daemon._ACTIVE_SCHEDULER", cron)
    previous = get_workflow_engine()
    set_workflow_engine(cron.workflow_engine)
    yield cron
    set_workflow_engine(previous)
    cron.scheduler.shutdown(wait=False)


@pytest.fixture
def alice(records: Any, call: Any) -> Any:  # noqa: F811
    """A tool call in the chat of Alice, an admin."""
    records.account()
    return call(_web())


async def _use(ctx: Any, tool: str, workflow_id: Any, **args: Any) -> dict[str, Any]:
    answer: dict[str, Any] = await HANDLERS[tool]({"workflow_id": workflow_id, **args}, ctx)
    return answer


async def test_a_pause_asked_for_in_the_chat_holds_and_names_the_person(live, alice, audit):
    said = await _use(alice, PAUSE, ORDERS)
    mark = live.workflow_engine.edits.paused(ORDERS)
    assert mark.by == ALICE
    assert said["paused"] == {"by": "Alice", "at": mark.at}
    assert said["waiting"]["count"] == 3
    assert live.workflow_engine.edits.paused(REPORT) is None
    [row] = audit
    assert (row["event_type"], row["action"]) == ("workflow.pause", ORDERS)
    assert (row["actor"], row["tenant_id"]) == (ALICE, HERE)
    assert row["details"] == {"workflow_id": ORDERS, "run_id": alice.run_id}


async def test_a_resume_ends_it_and_says_how_many_events_run_first(live, alice, audit):
    await _use(alice, PAUSE, ORDERS)
    said = await _use(alice, RESUME, ORDERS)
    assert said["paused"] is None
    assert said["resumed"]["by"] == "Alice"
    assert said["waiting"]["count"] == 3
    assert live.workflow_engine.edits.paused(ORDERS) is None
    assert audit[-1]["event_type"] == "workflow.resume"


async def test_a_second_pause_says_who_paused_it_first(live, alice, records, call):  # noqa: F811
    records.account(BOB, "owner", display_name="Bob")
    await _use(call(_web(BOB)), PAUSE, ORDERS)
    assert (await _use(alice, PAUSE, ORDERS))["paused"]["by"] == "Bob"


async def test_a_workflow_the_engine_holds_itself_names_nobody(live, alice, tmp_path):
    directory = tmp_path / "brain" / "workflows"
    directory.mkdir(parents=True)
    (directory / f"{ORDERS}.pause.json").write_text("not json")
    await live.workflow_engine.edits.reload()
    said = await _use(alice, PAUSE, ORDERS)
    assert set(said["paused"]) == {"reason"}
    assert "could not be read" in said["paused"]["reason"]


async def test_resuming_what_is_not_paused_says_so(alice, audit):
    said = await _use(alice, RESUME, ORDERS)
    assert "was not paused" in said["error"]
    assert audit == []


async def test_a_schedule_set_in_the_chat_is_in_force_at_once(live, alice, audit):
    said = await _use(alice, RESCHEDULE, REPORT, **LONDON)
    at = workflow_schedule.next_run(live, REPORT)
    assert (at.hour, at.minute, str(at.tzinfo)) == (14, 30, "Europe/London")
    schedule = said["schedule"]
    assert (schedule["cron"], schedule["timezone"]) == (LONDON["cron"], LONDON["timezone"])
    assert schedule["next_run"] == at.isoformat()
    assert schedule["set"]["by"] == "Alice"
    [row] = audit
    assert row["event_type"] == "workflow.reschedule"
    assert row["details"] == {"workflow_id": REPORT, "run_id": alice.run_id, **LONDON}


async def test_an_empty_schedule_goes_back_to_the_shipped_one(live, alice, audit):
    await _use(alice, RESCHEDULE, REPORT, **LONDON)
    said = await _use(alice, RESCHEDULE, REPORT, cron="", timezone="")
    assert said["schedule"]["set"] is None
    assert said["schedule"]["cron"] == "0 6 * * *"
    assert workflow_schedule.next_run(live, REPORT).hour == 6
    assert audit[-1]["event_type"] == "workflow.use_shipped_schedule"


@pytest.mark.parametrize(
    ("workflow_id", "args", "said"),
    [
        (REPORT, {"cron": "0 25 * * *", "timezone": "UTC"}, "refuses this schedule"),
        (REPORT, {"cron": "0 7 * * *", "timezone": "Mars/Base"}, "not a time zone"),
        (REPORT, {"cron": "0 7 * * *"}, "not a time zone"),
        (REPORT, {"cron": ["0 7 * * *"], "timezone": "UTC"}, "cron"),
        (REPORT, {}, "cron"),
        (ORDERS, LONDON, "no schedule to change"),
    ],
)
async def test_a_schedule_that_cannot_be_is_refused_with_the_reason(
    live, alice, audit, workflow_id, args, said
):
    before = workflow_schedule.next_run(live, workflow_id)
    assert said in (await _use(alice, RESCHEDULE, workflow_id, **args))["error"]
    assert workflow_schedule.next_run(live, workflow_id) == before
    assert audit == []


@pytest.mark.parametrize("workflow_id", ["nope", "", None, 7, "../order-flow", ".order-flow"])
@pytest.mark.parametrize("tool", TOOLS)
async def test_an_id_that_is_no_workflow_changes_nothing(alice, audit, tmp_path, tool, workflow_id):
    assert "error" in await _use(alice, tool, workflow_id, **LONDON)
    assert not (tmp_path / "brain").exists()
    assert audit == []


async def test_without_a_workflow_engine_it_says_so(alice):
    set_workflow_engine(None)
    assert "no workflows" in (await _use(alice, PAUSE, ORDERS))["error"]


def _a_member(records: Any, call: Any) -> Any:  # noqa: F811
    records.account(BOB, "member", display_name="Bob")
    return call(_web(BOB))


def _a_schedule(records: Any, call: Any) -> Any:  # noqa: F811
    records.account()
    return call(_web(), TriggerType.CRON)


def _a_sub_agent(records: Any, call: Any) -> Any:  # noqa: F811
    records.account()
    return call(_web(), TriggerType.SUB_AGENT, parent_run_id="the-admins-run", nesting_depth=1)


@pytest.mark.parametrize("ask", [_a_member, _a_schedule, _a_sub_agent])
@pytest.mark.parametrize("tool", TOOLS)
async def test_anybody_else_is_told_why_and_changes_nothing(
    records,  # noqa: F811
    call,  # noqa: F811
    audit,
    tmp_path,
    tool,
    ask,
):
    ctx = ask(records, call)
    answer = await _use(ctx, tool, REPORT, **LONDON)
    assert answer["refused"] is True
    assert answer["error"] == operator_access.refusal(ctx)
    assert not (tmp_path / "brain").exists()
    assert audit == []


async def test_who_asks_is_read_off_the_event_loop(alice, monkeypatch):
    seen: list[str] = []

    def off_the_loop(name: str, real: Any) -> Any:
        def run(*args: Any) -> Any:
            with pytest.raises(RuntimeError):
                asyncio.get_running_loop()
            seen.append(name)
            return real(*args)

        return run

    for name in ("refusal", "actor"):
        monkeypatch.setattr(
            operator_access, name, off_the_loop(name, getattr(operator_access, name))
        )
    assert "error" not in await _use(alice, PAUSE, ORDERS)
    assert seen == ["refusal", "actor"]


async def test_a_pause_set_in_the_chat_is_there_after_a_restart(alice, tmp_path):
    await _use(alice, PAUSE, ORDERS)
    again = WorkflowEdits(tmp_path)
    again.load()
    assert again.paused(ORDERS).by == ALICE
