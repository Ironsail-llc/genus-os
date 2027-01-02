"""What an edit does to runs in progress and to events that wait: no run changes
under way, and no event is lost, runs twice or overtakes another.

The events go through the real consumer, backlog and engine (``test_workflow_pause``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine import dedup
from robothor.engine.hooks import STREAM_PREFIX, EventHooks
from robothor.engine.manifest_store import ManifestError
from robothor.engine.models import AgentConfig, RunStatus, WorkflowRun, WorkflowStepStatus
from robothor.engine.tests import test_workflow_texts as bench
from robothor.engine.tests.test_hooks_tenancy import FakeStreams
from robothor.engine.tests.test_workflow_burst_drain import START, _expected, _slow_second_step
from robothor.engine.tests.test_workflow_pause import ALICE, BOB, DAY, WF, Instance
from robothor.engine.tests.test_workflow_texts import (
    SHIPPED,
    edited_file,
    history,
    read,
    run,
    save,
    says,
)

pytestmark = pytest.mark.asyncio

vt, instance, b = bench.vt, bench.instance, bench.b  # its fixtures

STEP = SHIPPED.index("  - id: claim")
FIRST = SHIPPED[STEP:].replace("{{ event.id }}", "{{ event.id }}:first")
CONCURRENT = SHIPPED.replace("requeue_if_busy", "concurrent")
KEYED = SHIPPED + 'concurrency_key: "{{ event.id }}"\n'
ONE_KEY = SHIPPED + 'concurrency_key: "{{ event.type }}"\n'
OVERLAPS = {"one at a time": SHIPPED, "concurrent": CONCURRENT, "keyed": KEYED, "one key": ONE_KEY}


def slow(b: Instance, seconds: float) -> list[tuple[str, float, float]]:
    """Every tool call takes ``seconds``; each is listed with when it began and ended."""
    calls: list[tuple[str, float, float]] = []
    tool = b.engine.runner.registry.execute.side_effect

    async def call(name: str, args: dict[str, Any], **kw: Any) -> Any:
        result = await tool(name, args, **kw)
        began = b.vt.now
        await asyncio.sleep(seconds)
        calls.append((args["ref"], began, b.vt.now))
        return result

    b.engine.runner.registry.execute.side_effect = call
    return calls


def events(b: Instance) -> list[str]:
    """The events that ran, in order, whatever the text said about them."""
    return [ref.split()[-1] for ref in b.handled()]


# ─── Runs in progress ────────────────────────────────────────────────


async def test_a_run_in_progress_finishes_on_the_text_it_started_with(instance, vt):
    text = SHIPPED[:STEP] + FIRST.replace("create_task", "slow_step").replace("claim", "first")
    text += SHIPPED[STEP:]
    b = instance(text)
    gate = _slow_second_step(b)  # the call named slow_step, here the first
    await b.publish(2)
    await vt.run_until(lambda: b.handled() == ["evt-0:first"])
    await save(b, says("new", text))
    gate.set()
    await vt.run_until()
    assert b.handled() == ["evt-0:first", "evt-0", "new evt-1:first", "new evt-1"]


async def test_a_run_in_progress_is_held_to_the_rate_limit_of_its_own_text(
    instance,
    vt,
):
    text = CONCURRENT[: CONCURRENT.index("  - id: claim")]
    text += FIRST.replace("create_task", "slow_step").replace("claim", "first") + SHIPPED[STEP:]
    b = instance(text)
    gate = _slow_second_step(b)
    await b.publish(1)
    await vt.run_until(lambda: b.handled() == ["evt-0:first"])
    await save(b, says("new", text) + "rate_limit_per_minute: 1\n")
    await b.publish(1, start=1)
    await vt.run_until(lambda: "new evt-1:first" in b.handled())  # the new limit is spent
    gate.set()
    await vt.run_until()
    at = dict(b.calls)
    assert at["evt-0"] == START, "the old text has room for its second call"
    assert at["new evt-1"] >= START + 60


async def test_a_run_in_progress_takes_its_agent_the_way_its_own_text_says(
    instance,
    vt,
):
    """A keyed workflow's run has its own copy of the agent; the edit takes the key away."""
    ask = "  - {id: ask, type: agent, agent_id: example-agent, message: go}\n"
    b = instance(KEYED.replace("concurrency_key", ask + "concurrency_key"))
    b.engine.runner.execute = AsyncMock(return_value=MagicMock(output_text="done"))
    b.engine.runner.execute.return_value.status.value = "completed"
    agent = AgentConfig(id="example-agent", name="Example", session_target="isolated")

    async def edit(name: str, args: dict[str, Any], **kw: Any) -> dict[str, Any]:
        await save(b, SHIPPED.replace("steps:\n", "steps:\n" + ask))
        assert await dedup.try_acquire("example-agent")  # and it is busy elsewhere
        return {"ok": True}

    b.engine.runner.registry.execute.side_effect = edit
    with (
        patch("robothor.engine.config.load_agent_config_or_reason", return_value=(agent, "")),
        patch("robothor.engine.delivery.deliver", new=AsyncMock()),
    ):
        done = await b.engine.execute(
            WF, trigger_type="cron", initial_context={"event": {"id": "evt"}}
        )
    assert done.status == RunStatus.COMPLETED
    assert vt.now == START, "it did not wait for the agent's other run"


@pytest.mark.parametrize("after", OVERLAPS.values(), ids=OVERLAPS)
@pytest.mark.parametrize("before", OVERLAPS.values(), ids=OVERLAPS)
async def test_a_run_still_waiting_for_a_free_slot_uses_the_new_text(instance, vt, before, after):
    """The engine is at its limit of runs when the event's turn comes; then the edit."""
    slot = asyncio.Event()

    @contextlib.asynccontextmanager
    async def full(lane: Any) -> Any:
        await slot.wait()
        yield

    b = instance(before)
    with patch("robothor.engine.workflow.run_slot", full):
        await b.publish(3)
        await vt.settle()
        await save(b, says("new", after))
        slot.set()
        await vt.run_until()
    assert b.handled() == ["new evt-0", "new evt-1", "new evt-2"]


async def test_a_scheduled_run_still_waiting_for_a_free_slot_uses_the_new_text(b):
    slot = asyncio.Event()

    @contextlib.asynccontextmanager
    async def full(lane: Any) -> Any:
        await slot.wait()
        yield

    with patch("robothor.engine.workflow.run_slot", full):
        waits = asyncio.create_task(run(b))
        await b.vt.settle()
        await save(b, says("new"))
        slot.set()
        assert await waits == "new evt"


@pytest.mark.parametrize("change", ["an edit", "a newer shipped file"])
async def test_a_run_that_waits_for_an_approval_finishes_on_its_own_text(
    instance,
    vt,
    change,
):
    """Over a restart too, and although the new text has no such step any more."""
    gated = SHIPPED.replace("steps:\n", "steps:\n  - {id: ask, type: approval, prompt: Go on}\n")
    b = instance(gated)
    answers = iter([WorkflowStepStatus.WAITING, WorkflowStepStatus.COMPLETED])

    async def ask(self: Any, step: Any, run: Any, result: Any) -> None:
        result.status = next(answers)

    with patch("robothor.engine.workflow.WorkflowEngine._run_approval_step", ask):
        b.engine._persist_step.return_value = None
        await b.publish(1)
        await vt.run_until()
        # The resume point is part of the waiting step transaction now.
        [waiting] = b.engine._persist_step.call_args_list
        suspended, step = waiting.args
        assert step.status == WorkflowStepStatus.WAITING
        assert waiting.kwargs["approval"][0].id == step.step_id
        b.engine._persist_run_end.assert_not_called()
        assert suspended.status == RunStatus.AWAITING_APPROVAL
        stored = json.loads(json.dumps(suspended.context, default=str))

        if change == "an edit":
            await save(b, says("new"))
        else:
            b.data = says("new")
        await b.restart()
        # This double stands in for loading the suspended hook, including
        # the service role the engine persisted with its approval.
        assert suspended.trigger_type == "hook"
        assert suspended.user_id == f"service:workflow:{WF}"
        assert stored["_resume"]["service_role"] == suspended.user_role == "service"
        loaded = WorkflowRun(
            id=suspended.id,
            workflow_id=WF,
            status=suspended.status,
            context=stored,
            trigger_type=suspended.trigger_type,
            user_id=suspended.user_id,
            user_role=stored["_resume"]["service_role"],
        )
        found = (loaded, stored["_resume_step"])
        with (
            patch.object(b.engine, "_load_suspended_run", return_value=found),
            patch.object(b.engine, "_claim_decided_run", return_value="claimed") as claim,
            patch("robothor.engine.approvals.begin_continuation", return_value=True) as begin,
        ):
            finished = await b.engine.resume_run(suspended.id)
        claim.assert_called_once_with(loaded, "ask")
        begin.assert_called_once_with(loaded, "ask")

    assert finished.status == RunStatus.COMPLETED, finished.error_message
    assert b.handled() == ["evt-0"]
    assert gated not in finished.context.values(), "kept only as long as the run needs it"
    assert await run(b) == "new evt"


async def test_a_run_suspended_by_an_earlier_release_goes_on(instance, vt):
    """Its context says nothing of a text."""
    b = instance()
    before = WorkflowRun(
        workflow_id=WF,
        status=RunStatus.AWAITING_APPROVAL,
        context={"steps": {}, "event": {"id": "evt-0"}},
    )
    with (
        patch.object(b.engine, "_load_suspended_run", return_value=(before, "claim")),
        patch.object(b.engine, "_claim_decided_run", return_value="claimed") as claim,
        patch("robothor.engine.approvals.begin_continuation", return_value=True) as begin,
    ):
        finished = await b.engine.resume_run(before.id)
    claim.assert_called_once_with(before, "claim")
    begin.assert_called_once_with(before, "claim")
    assert finished.status == RunStatus.COMPLETED
    assert b.handled() == ["evt-0"]


# ─── Events that wait ────────────────────────────────────────────────


async def test_events_that_waited_out_a_pause_run_on_the_new_text(instance, vt):
    b = instance()
    await b.pause()
    await b.publish(3)
    await vt.settle()
    await save(b, says("new"))
    await vt.run_until()
    assert b.handled() == []
    await b.resume()
    await vt.run_until()
    assert b.handled() == ["new evt-0", "new evt-1", "new evt-2"]


@pytest.mark.parametrize("restart", [False, True], ids=["", "and a restart"])
@pytest.mark.parametrize("after", OVERLAPS.values(), ids=OVERLAPS)
@pytest.mark.parametrize("before", OVERLAPS.values(), ids=OVERLAPS)
async def test_an_edit_in_the_middle_of_a_burst_runs_each_event_once_in_order(
    instance,
    vt,
    before,
    after,
    restart,
):
    b = instance(before)
    await b.publish(300)
    await vt.run_until(lambda: len(b.calls) >= 70)
    await save(b, says("new", after))
    if restart:
        await vt.settle()
        await b.restart()
    await b.publish(20, start=300)
    await vt.run_until()
    assert events(b) == _expected(320)
    first = next(n for n, ref in enumerate(b.handled()) if ref.startswith("new"))
    assert first <= 170, "the next run already uses it, give or take those admitted before"
    assert all(ref.startswith("new") for ref in b.handled()[first:])
    assert b.redis.dlq() == 0


@pytest.mark.parametrize("before", OVERLAPS.values(), ids=OVERLAPS)
async def test_an_edit_during_a_pause_runs_what_waited_one_at_a_time(
    instance,
    vt,
    before,
):
    """Whatever the old text allowed: the new one has no two runs at once."""
    b = instance(before)
    calls = slow(b, 2)
    await b.publish(150)
    await vt.run_until(lambda: len(calls) >= 3)
    await b.pause()
    await vt.run_until()  # those under way end
    ran = len(calls)
    await b.publish(5, start=150)
    await save(b, says("new"))
    vt.now += 3 * DAY
    await b.resume()
    await vt.run_until(limit=4 * DAY)
    assert events(b) == _expected(155)
    new = calls[ran:]
    assert all(ref.startswith("new") for ref, _, _ in new)
    assert all(later[1] >= earlier[2] for earlier, later in zip(new, new[1:], strict=False))


@pytest.mark.parametrize("before", ["concurrent", "keyed"])
async def test_runs_that_overlap_end_before_the_first_that_may_not(
    instance,
    vt,
    before,
):
    b = instance(OVERLAPS[before])
    calls = slow(b, 30)
    await b.publish(5)
    await vt.settle()
    await save(b, says("new"))
    await b.publish(3, start=5)
    await vt.run_until()
    old, new = calls[:5], calls[5:]
    assert {began for _, began, _ in old} == {START}, "all five at once"
    assert [ref for ref, _, _ in new] == ["new evt-5", "new evt-6", "new evt-7"]
    assert [began - START for _, began, _ in new] == [30, 60, 90]


@pytest.mark.parametrize("after", ["concurrent", "keyed"])
async def test_an_edit_that_lets_runs_overlap_is_in_force_at_once(
    instance,
    vt,
    after,
):
    b = instance()
    calls = slow(b, 30)
    await b.publish(10)
    await vt.settle()
    await save(b, says("new", OVERLAPS[after]))
    await vt.run_until()
    assert events(b) == _expected(10)
    assert max(ended for _, _, ended in calls) - START <= 90, "not one after another"


async def test_runs_of_one_key_do_not_overlap_across_an_edit(instance, vt):
    b = instance(ONE_KEY)
    calls = slow(b, 30)
    await b.publish(3)
    await vt.settle()
    await save(b, says("new", ONE_KEY))
    await b.publish(2, start=3)
    await vt.run_until()
    assert [ref for ref, _, _ in calls] == ["evt-0", *(f"new evt-{n}" for n in range(1, 5))]
    assert [began - START for _, began, _ in calls] == [0, 30, 60, 90, 120]


async def test_a_lower_rate_limit_holds_for_the_next_run(instance, vt):
    b = instance()
    await b.publish(1)
    await vt.run_until()
    await save(b, says("new") + "rate_limit_per_minute: 1\n")
    await b.publish(3, start=1)
    await vt.run_until()
    times = [at - START for _, at in b.calls]
    assert events(b) == _expected(4)
    assert times[2] - times[1] >= 60
    assert times[3] - times[2] >= 60


async def test_events_that_wait_run_although_the_new_text_does_not_listen(
    instance,
    vt,
):
    """They came while it did; after a restart too."""
    b = instance()
    await b.publish(150)
    await vt.run_until(lambda: len(b.calls) >= 60)
    await b.pause()
    await b.publish(3, start=150)
    await vt.settle()
    triggers = SHIPPED[SHIPPED.index("triggers:") : SHIPPED.index("steps:")]
    await save(b, says("new").replace(triggers, ""))
    await b.publish(1, start=153)  # nobody listens any more
    await b.restart()
    await b.resume()
    await vt.run_until()
    assert events(b) == _expected(153)


# ─── A saved text that no longer loads when the engine starts ────────


@pytest.fixture
async def broken(instance, vt):
    """Two events arrived after a start that could not use the saved text."""
    b = instance()
    await save(b, says("new"))
    edited_file(b).write_text(says("new").replace("steps:", "steps"))
    await b.restart()
    await b.publish(2)
    await vt.run_until()
    return b


async def test_it_starts_nothing_keeps_the_events_and_says_why(broken):
    assert broken.handled() == [], "not even on the shipped text, which somebody replaced"
    assert broken.waiting()[0] == 2
    why = broken.engine.edits.paused(WF).why()
    assert "does not load" in why
    assert "line 8" in why
    now = await read(broken)
    assert now["text"] == edited_file(broken).read_text(), "to be put right in the editor"
    assert (now["edited"], now["shipped_text"]) == (True, SHIPPED)
    assert now["error"]["line"] == 8
    assert now["error"]["msg"].startswith("line 8: ")


async def test_resuming_does_not_run_the_shipped_text(broken, vt):
    with pytest.raises(ManifestError) as refused:
        await broken.resume()
    assert refused.value.status_code == 409
    assert "does not load" in str(refused.value.detail)
    await vt.run_until()
    assert broken.handled() == []


@pytest.mark.parametrize(
    ("change", "handled"),
    [
        (lambda b: save(b, says("newer")), ["newer evt-0", "newer evt-1"]),
        (lambda b: b.engine.texts.use_shipped(WF, ALICE), ["evt-0", "evt-1"]),
    ],
    ids=["a text that loads", "the shipped text"],
)
async def test_the_events_run_once_the_text_is_right(broken, vt, change, handled):
    await change(broken)
    await broken.publish(1, start=2)
    await vt.run_until()
    assert broken.handled()[:2] == handled
    assert events(broken) == _expected(3)
    assert broken.waiting() == (0, None)


async def test_the_events_run_after_a_start_that_can_use_it_again(broken, vt):
    """A newer release loads the text, say. Nobody resumed anything."""
    edited_file(broken).write_text(says("new"))
    await broken.restart()
    await vt.run_until()
    assert broken.handled() == ["new evt-0", "new evt-1"]


async def test_a_person_s_pause_outlasts_the_repair(broken, vt):
    await broken.pause(BOB)
    await save(broken, says("newer"))
    await vt.run_until()
    assert broken.handled() == []
    assert broken.engine.edits.paused(WF).by == BOB
    await broken.resume()
    await vt.run_until()
    assert broken.handled() == ["newer evt-0", "newer evt-1"]


async def test_a_file_that_cannot_be_read_holds_it_too(instance, vt):
    b = instance()
    await save(b, says("new"))
    edited_file(b).write_bytes(b"\xff\xfe")
    await b.restart()
    await b.publish(1)
    await vt.run_until()
    assert b.handled() == []
    now = await read(b)
    assert (now["shipped_text"], now["error"]["line"]) == (SHIPPED, None)
    await save(b, says("newer"))
    await vt.run_until()
    assert b.handled() == ["newer evt-0"]


async def test_an_edit_saved_before_the_check_knew_its_fault_runs_on(instance, vt):
    """An older engine took it. A newer one that knows its fault does not stop a workflow
    that ran the day before: the page names it, and the next save has to put it right."""
    b = instance()
    old = says("old").replace("    tool_name", "    on_failure: stop\n    tool_name")
    edited_file(b).parent.mkdir(parents=True)
    edited_file(b).write_text(old)
    await b.restart()
    await b.publish(2)
    await vt.run_until()
    assert b.handled() == ["old evt-0", "old evt-1"]
    now = await read(b)
    assert (now["text"], now["edited"], now["error"]) == (old, True, None)
    [fault] = [said for said in now["problems"] if "abort or skip" in said]
    assert fault.startswith("Line 11: ")
    with pytest.raises(ManifestError) as refused:
        await save(b, old.replace("old", "newer"))
    assert [said["line"] for said in refused.value.detail] == [11]
    await save(b, says("newer"))
    assert await run(b) == "newer evt"


@pytest.mark.parametrize("restore", [False, True])
async def test_a_file_in_another_encoding_is_put_right_from_the_page(instance, restore):
    """The page shows what it can of it, and goes by that."""
    b = instance()
    await save(b, says("new"))
    edited_file(b).write_bytes(says("newer").encode("utf-16"))
    await b.restart()
    now, (_, saved, _) = await read(b), await history(b)
    assert "not text" in now["error"]["msg"]
    if restore:
        await b.engine.texts.restore(WF, saved["stamp"], ALICE, written_from=now["read_stamp"])
    else:
        await save(b, says("right"), written_from=now["read_stamp"])
    assert await run(b) == ("new evt" if restore else "right evt")
    assert (await read(b))["error"] is None


# ─── Which streams the engine reads ──────────────────────────────────


async def test_the_engine_reads_the_streams_of_the_edited_text(instance, vt):
    """An agent listened to them when the edit was saved, and is gone since."""
    b = instance()
    b.engine.texts.streams = frozenset({"platform", "billing"})
    await save(b, says("new").replace("stream: platform", "stream: billing"))
    await b.restart()
    hooks, streams = EventHooks(b.config, MagicMock(), b.engine), FakeStreams()
    streams.on_idle = hooks._stop_event.set
    with (
        patch("redis.asyncio.Redis", return_value=streams),
        patch.object(hooks, "resume_workflow_backlog", AsyncMock()),
        patch.object(hooks, "_may_read_group", AsyncMock(return_value=True)),
    ):
        started = asyncio.create_task(hooks.start())
        await vt.run_until(started.done)
    assert f"{STREAM_PREFIX}billing" in {stream for stream, _ in streams.created}
    assert {"platform", "billing"} <= b.engine.texts.streams


# ─── More than one engine replica ────────────────────────────────────


@pytest.fixture
def replicas(instance, monkeypatch) -> tuple[Instance, Instance]:
    monkeypatch.setenv("ROBOTHOR_HA_LEADER_ENABLED", "1")
    return instance(), instance()


async def test_a_text_saved_on_another_replica_is_the_next_run_s(replicas):
    leader, other = replicas
    await save(other, says("new"))
    assert await run(leader) == "new evt"
    await other.engine.texts.use_shipped(WF, ALICE)
    assert await run(leader) == "evt"


async def test_a_change_from_a_text_replaced_on_another_replica_is_refused(replicas):
    leader, other = replicas
    opened = (await read(leader))["read_stamp"]
    await save(other, says("new"))
    with pytest.raises(ManifestError) as refused:
        await save(leader, says("mine"), BOB, written_from=opened)
    assert refused.value.status_code == 409
    assert (await read(leader))["text"] == says("new")


async def test_a_text_put_right_on_another_replica_lets_the_leader_go_on(replicas):
    leader, other = replicas
    await save(leader, says("new"))
    edited_file(leader).write_text("id: order-flow\nsteps\n")
    await leader.engine.execute(WF, trigger_type="cron", initial_context={"event": {"id": "evt"}})
    assert leader.handled() == []
    await save(other, says("newer"))
    assert await run(leader) == "newer evt"
