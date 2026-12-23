"""The main agent changes a workflow for an owner or admin.

The six workflow tools do what the buttons on the page do. Held down here, with
the calls the engine builds (``test_operator_access.py``) and a real scheduler:
who is refused and changes nothing, who is offered them, and what a pause, a
resume and another schedule do. For the text: ``test_workflow_text_tools.py``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from robothor.engine import operator_access, workflow_schedule
from robothor.engine.models import AgentConfig
from robothor.engine.tests.test_admin_workflows import running
from robothor.engine.tests.test_operator_access import (  # noqa: F401 - fixtures
    ALICE,
    BOB,
    HERE,
    ROOM,
    _web,
    call,
    records,
)
from robothor.engine.tests.test_operator_instructions_tools import (  # noqa: F401 - fixture
    NOT_ALLOWED,
    registry,
)
from robothor.engine.tools.dispatch import builtin_handlers
from robothor.engine.workflow_edits import WorkflowEdits
from robothor.engine.workflow_registry import get_workflow_engine, set_workflow_engine

if TYPE_CHECKING:
    from pathlib import Path

PAUSE, RESUME, RESCHEDULE = ("pause_workflow", "resume_workflow", "reschedule_workflow")
READ, EDIT, RESTORE = ("read_workflow", "edit_workflow", "restore_workflow")
TOOLS = (PAUSE, RESUME, RESCHEDULE, READ, EDIT, RESTORE)
REPORT = "nightly-report"  # runs on a schedule
ORDERS = "order-flow"  # runs on events
LONDON = {"cron": "30 14 * * *", "timezone": "Europe/London"}
#: Something for every argument of every one of them.
ANY = {**LONDON, "text": "id: x", "reason": "Because.", "read_stamp": "x", "version": "x"}


@pytest.fixture
def row_security() -> bool:
    """The people are read under row-level security, as in a deployment that has it."""
    return True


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
    handler = builtin_handlers()[tool]
    answer: dict[str, Any] = await handler({"workflow_id": workflow_id, **args}, ctx)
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
    assert "error" in await _use(alice, tool, workflow_id, **ANY)
    assert not (tmp_path / "brain").exists()
    assert audit == []


async def test_without_a_workflow_engine_it_says_so(alice):
    set_workflow_engine(None)
    assert "no workflows" in (await _use(alice, PAUSE, ORDERS))["error"]


@pytest.mark.parametrize("ask", NOT_ALLOWED.values(), ids=NOT_ALLOWED)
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
    answer = await _use(ctx, tool, REPORT, **ANY)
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


@pytest.mark.parametrize("tool", TOOLS)
async def test_an_admin_is_refused_where_others_write_and_not_in_their_own_chat(
    records,  # noqa: F811
    call,  # noqa: F811
    tool,
):
    records.account()
    shared, own = call(_web(), detail=f"webchat:{ROOM}"), call(_web())
    if tool == RESUME:
        await _use(own, PAUSE, REPORT)
    read = await _use(own, READ, REPORT)
    args = {**ANY, "text": f"{read['text']}# seen\n", "read_stamp": read["read_stamp"]}
    if tool == RESTORE:
        await _use(own, EDIT, REPORT, **args)
        read = await _use(own, READ, REPORT)
        args["version"] = read["earlier_versions"][0]["version"]
        args["read_stamp"] = read["read_stamp"]
    assert "chat of your own" in (await _use(shared, tool, REPORT, **args))["error"]
    assert "error" not in await _use(own, tool, REPORT, **args)


# ─── Who is offered them, and what they are told ─────────────────────


@pytest.mark.parametrize("tier", ["", "standard", "elevated", "unrestricted"])
def test_only_the_main_agent_is_offered_them(registry, tier):  # noqa: F811
    def offered(agent_id: str, **fields: Any) -> set[str]:
        config = AgentConfig(id=agent_id, name="Example", **fields)
        return set(TOOLS) & set(registry.get_tool_names(config, tier=tier))

    assert offered("main") == set(TOOLS)
    assert offered("main", tools_allowed=["read_file"]) == set(TOOLS)
    assert offered("main", tools_denied=[PAUSE]) == set(TOOLS) - {PAUSE}
    assert offered("example-agent", tools_allowed=["read_file", *TOOLS]) == set()


def test_a_run_that_only_looks_gets_only_the_read(registry):  # noqa: F811
    """Plan mode, and the run that composes what another turn may send."""
    from robothor.engine.ambient import composing_config

    main = AgentConfig(id="main", name="Main")
    assert set(TOOLS) & set(registry.get_readonly_tool_names(main)) == {READ}
    assert set(TOOLS) & set(registry.get_tool_names(composing_config(main))) <= {READ}


@pytest.mark.parametrize("tool", TOOLS)
def test_an_interrupted_call_does_not_hold_back_the_next(alice, tool):
    """The journal of outside writes would refuse the tool for a day after one,
    or answer a second pause from the first one's result."""
    from robothor.engine.runtime import effect_dispatch

    assert effect_dispatch._bypass(tool, {}, alice)


def test_the_tools_say_what_becomes_of_the_events(registry):  # noqa: F811
    def told(tool: str) -> str:
        return str(registry.get_schema(tool)["function"]["description"])

    for tool in TOOLS:
        assert "owner or admin" in told(tool)
        assert tool == READ or "never because" in told(tool)
        assert "list_workflows" in str(registry.get_schema(tool))
        parameters = registry.get_schema(tool)["function"]["parameters"]
        assert parameters["required"] == list(parameters["properties"])
    assert "not made up" in told(PAUSE)
    for words in ("order", "once"):
        assert words in told(RESUME), words
    assert "time zone" in told(RESCHEDULE)
    assert registry.get_schema(RESCHEDULE)["function"]["parameters"]["required"] == [
        "workflow_id",
        "cron",
        "timezone",
    ]


@pytest.mark.parametrize(
    ("query", "tool"),
    [
        ("pause a workflow", PAUSE),
        ("stop a workflow from running for now", PAUSE),
        ("put the order workflow on hold", PAUSE),
        ("resume a paused workflow", RESUME),
        ("let a workflow run again", RESUME),
        ("change a workflow's schedule", RESCHEDULE),
        ("make a workflow run at another time", RESCHEDULE),
        ("run the nightly report workflow later", RESCHEDULE),
        ("read a workflow's text", READ),
        ("show me the steps of a workflow", READ),
        ("edit a workflow", EDIT),
        ("change a step of the order workflow", EDIT),
        ("change what a workflow does", EDIT),
        ("undo the last change to a workflow", RESTORE),
        ("put an earlier version of a workflow back", RESTORE),
        ("restore the shipped version of the workflow", RESTORE),
    ],
)
def test_the_main_agent_finds_them_in_the_words_people_use(registry, query, tool):  # noqa: F811
    names = registry.get_tool_names(AgentConfig(id="main", name="Main"))
    assert tool in [hit["name"] for hit in registry.search_tools(names, query, limit=3)]


def test_only_the_main_agent_is_told_it_can(registry):  # noqa: F811
    from robothor.engine.capabilities import Facts, assess
    from robothor.engine.tools.constants import OPERATOR_ACCESS_TOOLS

    def told(agent_id: str) -> list[Any]:
        names = registry.get_tool_names(AgentConfig(id=agent_id, name="Example"))
        return [c for c in assess(names, Facts(agent_id=agent_id)) if set(c.tools) & set(TOOLS)]

    [line] = told("main")
    assert line.available and set(line.tools) == OPERATOR_ACCESS_TOOLS
    assert "owner or admin" in line.note
    assert told("example-agent") == []


def test_the_tools_beside_them_say_that_a_workflow_can_be_paused(registry):  # noqa: F811
    for tool in ("list_workflows", "run_workflow"):
        assert "paused" in registry.get_schema(tool)["function"]["description"], tool
