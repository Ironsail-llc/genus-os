"""An admin's edit of a workflow: what a save takes, refuses and keeps.

What an edit does to runs and to events that wait: ``test_workflow_text_events.py``.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any
from unittest.mock import patch

import pytest

from robothor.engine import workflow_texts as texts
from robothor.engine.manifest_store import ManifestError
from robothor.engine.tests.test_workflow_burst_drain import GROUP, STREAM, virtual_time
from robothor.engine.tests.test_workflow_pause import ALICE, BOB, WF, Instance, Kept
from robothor.engine.workflow import WorkflowEngine

pytestmark = pytest.mark.asyncio

SHIPPED = """\
id: order-flow
name: Order flow
triggers:
  - type: hook
    stream: platform
    event_type: platform.order.created
    requeue_if_busy: true
steps:
  - id: claim
    type: tool
    tool_name: create_task
    tool_args:
      ref: "{{ event.id }}"
"""
SCHEDULED = SHIPPED.replace("steps:\n", '  - {type: cron, cron: "0 6 * * *"}\nsteps:\n')


def says(word: str, text: str = SHIPPED) -> str:
    """The text with steps that mark what they handle with ``word``."""
    return text.replace("{{ event.id }}", word + " {{ event.id }}")


@pytest.fixture
def vt() -> Any:
    with virtual_time() as clock:
        yield clock


@pytest.fixture
def instance(engine_config: Any, vt: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    kept = Kept()
    for name in ("keep", "oldest", "remove", "counts"):
        monkeypatch.setattr(f"robothor.engine.workflow_waiting.{name}", getattr(kept, name))

    def build(text: str = SHIPPED) -> Instance:
        return Instance(engine_config, vt, text)

    return build


@pytest.fixture
def b(instance: Any) -> Instance:
    return instance()


async def save(b: Instance, text: str, by: str = ALICE, **kw: Any) -> None:
    await texts.save(b.engine, WF, text, by, **kw)


async def run(b: Instance) -> str:
    """Which text the next run uses, by what its step says."""
    await b.engine.execute(WF, trigger_type="cron", initial_context={"event": {"id": "evt"}})
    return b.handled()[-1]


def edited_file(b: Instance) -> Any:
    return b.config.workspace / "brain" / "workflows" / f"{WF}.yaml"


# ─── Saving ──────────────────────────────────────────────────────────


async def test_the_next_run_uses_the_saved_text(b):
    assert await run(b) == "evt"
    await save(b, says("new"))
    assert await run(b) == "new evt"


async def test_the_shipped_file_is_not_touched(b):
    await save(b, says("new"))
    assert b.shipped.read_text() == SHIPPED
    assert edited_file(b).read_text() == says("new")


async def test_a_restart_and_a_newer_shipped_file_keep_the_edit(b):
    await save(b, says("new"))
    b.data = says("newer shipped")
    await b.restart()
    assert await run(b) == "new evt"


async def test_the_command_line_sees_the_edit_too(b):
    await save(b, says("new").replace("Order flow", "Orders, edited"))
    listing = WorkflowEngine(b.config, None)  # type: ignore[arg-type]
    listing.load_workflows(b.shipped.parent)
    assert [wf.name for wf in listing.list_workflows()] == ["Orders, edited"]


async def test_line_endings_from_another_system_are_one_text(b):
    await save(b, says("new").replace("\n", "\r\n"))
    before = await texts.read(b.engine, WF)
    await b.restart()
    assert (await texts.read(b.engine, WF))["stamp"] == before["stamp"]


async def test_a_text_that_changes_nothing_is_no_version(b):
    await save(b, SHIPPED)
    assert await texts.history(b.engine, WF) == []
    await save(b, says("new"))
    await save(b, says("new"), BOB)
    assert [v["actor"] for v in await texts.history(b.engine, WF)] == [ALICE, ""]


async def test_an_edit_of_a_removed_workflow_is_kept_and_not_run(b, engine_config):
    await save(b, says("new"))
    b.shipped.unlink()
    engine = WorkflowEngine(engine_config, None)  # type: ignore[arg-type]
    engine.load_workflows(b.shipped.parent)
    assert engine.list_workflows() == []
    assert edited_file(b).is_file()


# ─── Refused, with the reason ────────────────────────────────────────


@pytest.mark.parametrize("line", range(1, SHIPPED.count("\n") + 1))
async def test_a_missing_colon_is_refused_and_the_line_named(b, line):
    lines = SHIPPED.splitlines()
    lines[line - 1] = lines[line - 1].replace(":", "", 1)
    with pytest.raises(ManifestError) as refused:
        await save(b, "\n".join(lines))
    assert refused.value.status_code == 422
    said = str(refused.value.detail)
    # The last one still is YAML: its step's arguments are a word now.
    assert re.search(rf"\blines? .*\b{line}\b", said) or (line == 13 and "'claim'" in said)


FIRST_STEP = SHIPPED.index("  - id: claim")
REFUSED = {
    "nothing": ("", "settings"),
    "only words": ("just words\n", "settings"),
    "a list": ("- id: order-flow\n", "settings"),
    "a tab": (SHIPPED.replace("    type: tool", "\ttype: tool"), "line 10"),
    "a character no text has": (SHIPPED + "# \x07\n", "character"),
    "steps that are no list": (SHIPPED[:FIRST_STEP].rstrip() + " later\n", "steps"),
    "a step that is a word": (SHIPPED + "  - later\n", "steps"),
    "triggers that are no list": (SHIPPED.replace("triggers:", "triggers: later\nold:"), "triggers"),
    "a step without an id": (SHIPPED.replace("- id: claim\n    type", "- type"), "id"),
    "an unknown kind of step": (SHIPPED.replace("type: tool", "type: teleport"), "teleport"),
    "the same step twice": (SHIPPED + SHIPPED[FIRST_STEP:], "duplicate step id 'claim'"),
    "a setting of another shape": (SHIPPED + "delivery: later\n", "load"),
    "another id": (SHIPPED.replace("id: order-flow", "id: another-flow"), "'order-flow'"),
    "no id": (SHIPPED.split("\n", 1)[1], "'order-flow'"),
    "a stream nobody reads": (SHIPPED.replace("stream: platform", "stream: billing"), "'billing'"),
    "two schedules": (
        SCHEDULED.replace("steps:\n", '  - {type: cron, cron: "0 7 * * *"}\nsteps:\n'),
        "one schedule",
    ),
    "a schedule that cannot be": (SCHEDULED.replace("0 6 *", "0 25 *"), "schedule"),
    "a schedule in no zone": (SCHEDULED.replace('* *"', '* *", timezone: Mars/Base'), "Mars/Base"),
    "too long a text": (SHIPPED + "#" * texts.MAX_CHARS, f"{texts.MAX_CHARS:,}"),
}


@pytest.mark.parametrize(("text", "words"), REFUSED.values(), ids=REFUSED)
async def test_a_text_the_engine_cannot_use_is_refused_with_the_reason(b, text, words):
    before = b.engine.get_workflow(WF)
    with pytest.raises(ManifestError) as refused:
        await save(b, text)
    assert refused.value.status_code == 422
    assert words in str(refused.value.detail)
    assert b.engine.get_workflow(WF) is before
    assert not (b.config.workspace / "brain").exists()


async def test_after_a_refusal_the_last_good_edit_runs(b):
    await save(b, says("new"))
    with pytest.raises(ManifestError):
        await save(b, says("newer").replace("steps:", "steps"))
    assert await run(b) == "new evt"
    await b.restart()
    assert await run(b) == "new evt"


async def test_another_event_of_a_stream_the_engine_reads_is_heard_at_once(b, vt):
    await save(b, SHIPPED.replace("order.created", "order.paid"))
    await b.publish(1)  # an order that was created
    paid = {b"type": b"platform.order.paid", b"id": b"evt-paid", b"payload": b"{}"}
    await b.hooks._dispatch(STREAM, b"9-0", paid, b.redis, GROUP)
    await vt.run_until()
    assert b.handled() == ["evt-paid"]


async def test_the_streams_of_the_text_in_force_need_no_consumer(b):
    """Redis is away, so the engine reads no stream: an edit of a step is still saved."""
    b.engine.streams = frozenset()
    await save(b, says("new"))
    assert await run(b) == "new evt"


@pytest.mark.parametrize("workflow_id", ["another-flow", "../order-flow", "", ".history", "a/b"])
async def test_an_unknown_workflow(b, workflow_id):
    for change in (
        texts.save(b.engine, workflow_id, says("new"), ALICE),
        texts.use_shipped(b.engine, workflow_id, ALICE),
        texts.restore(b.engine, workflow_id, "20260101T000000.000000Z", ALICE),
        texts.read(b.engine, workflow_id),
        texts.history(b.engine, workflow_id),
    ):
        with pytest.raises(ManifestError) as refused:
            await change
        assert refused.value.status_code == 404


async def test_a_shipped_workflow_whose_id_is_a_path_is_not_written(instance, engine_config):
    b = instance(SHIPPED.replace("id: order-flow", "id: ../../outside"))
    with pytest.raises(ManifestError) as refused:
        await texts.save(
            b.engine, "../../outside", says("new").replace("order-flow", "../../outside"), ALICE
        )
    assert refused.value.status_code == 422
    assert not list(engine_config.workspace.parent.rglob("outside*"))


async def test_a_directory_that_is_a_link_is_not_written_through(b, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    (b.config.workspace / "brain").mkdir()
    (b.config.workspace / "brain" / "workflows").symlink_to(elsewhere)
    with pytest.raises(ManifestError) as refused:
        await save(b, says("new"))
    assert refused.value.status_code == 422
    assert "link" in str(refused.value.detail)
    assert list(elsewhere.iterdir()) == []
    assert await run(b) == "evt"


async def test_a_full_disk_leaves_the_text_in_force(b):
    await save(b, says("new"))
    full = patch("robothor.engine.manifest_store.write_atomically", side_effect=OSError(28, "x"))
    with full, pytest.raises(ManifestError) as refused:
        await save(b, says("newer"))
    assert refused.value.status_code == 422
    assert await run(b) == "new evt"
    assert [v["actor"] for v in await texts.history(b.engine, WF)] == [ALICE, ""]


# ─── Two people at once ──────────────────────────────────────────────


async def test_of_two_saves_from_the_same_read_one_is_kept(b):
    opened = (await texts.read(b.engine, WF))["stamp"]
    saved, refused = await asyncio.gather(
        save(b, says("mine"), ALICE, written_from=opened),
        save(b, says("yours"), BOB, written_from=opened),
        return_exceptions=True,
    )
    assert saved is None
    assert isinstance(refused, ManifestError)
    assert refused.status_code == 409
    assert "read it again" in str(refused.detail)
    assert await run(b) == "mine evt"


async def test_a_change_from_a_text_that_is_gone_is_refused(b):
    opened = (await texts.read(b.engine, WF))["stamp"]
    await save(b, says("new"), written_from=opened)
    first = (await texts.history(b.engine, WF))[-1]["stamp"]
    for late in (
        texts.restore(b.engine, WF, first, BOB, written_from=opened),
        texts.use_shipped(b.engine, WF, BOB, written_from=opened),
    ):
        with pytest.raises(ManifestError) as refused:
            await late
        assert refused.value.status_code == 409
    assert await run(b) == "new evt"


async def test_a_request_that_ends_early_leaves_file_and_engine_the_same(b, vt, monkeypatch):
    async def thread(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        result = fn(*args, **kwargs)
        await asyncio.sleep(0)  # and the loop goes on meanwhile, as with a real one
        return result

    monkeypatch.setattr(asyncio, "to_thread", thread)
    saving = asyncio.create_task(save(b, says("new")))
    while not edited_file(b).exists():
        await asyncio.sleep(0)
    saving.cancel()
    with pytest.raises(asyncio.CancelledError):
        await saving
    await vt.settle()
    assert await run(b) == "new evt"


# ─── History ─────────────────────────────────────────────────────────


async def test_the_first_version_is_the_shipped_one(b):
    await save(b, says("one"), ALICE, reason="say one")
    await save(b, says("two"), BOB)
    newest, middle, first = await texts.history(b.engine, WF)
    assert [(v["actor"], v["reason"], v["shipped"]) for v in (newest, middle, first)] == [
        (BOB, "", False),
        (ALICE, "say one", False),
        ("", "", True),
    ]
    assert [v["in_use"] for v in (newest, middle, first)] == [True, False, False]
    assert (await texts.version(b.engine, WF, first["stamp"]))["text"] == SHIPPED


async def test_a_restored_version_runs_next_and_is_a_version_itself(b):
    await save(b, says("one"), ALICE)
    await save(b, says("two"), ALICE)
    one = (await texts.history(b.engine, WF))[1]
    await texts.restore(b.engine, WF, one["stamp"], BOB)
    assert await run(b) == "one evt"
    versions = await texts.history(b.engine, WF)
    assert len(versions) == 4
    assert (versions[0]["actor"], versions[0]["in_use"]) == (BOB, True)
    assert "restored" in versions[0]["reason"].lower()


async def test_the_first_edit_can_be_undone_from_the_history(b):
    await save(b, says("new"))
    await texts.restore(b.engine, WF, (await texts.history(b.engine, WF))[-1]["stamp"], ALICE)
    assert await run(b) == "evt"
    assert (await texts.read(b.engine, WF))["edited"] is None, "it is the shipped text again"


async def test_using_the_shipped_version_takes_the_edit_away(b):
    await save(b, says("new"))
    await texts.use_shipped(b.engine, WF, BOB)
    assert await run(b) == "evt"
    assert not edited_file(b).exists()
    newest = (await texts.history(b.engine, WF))[0]
    assert (newest["actor"], newest["shipped"], newest["in_use"]) == (BOB, True, True)

    b.data = says("newer shipped")
    await b.restart()
    assert await run(b) == "newer shipped evt", "and updates reach it again"


async def test_using_the_shipped_version_when_it_is_in_use_changes_nothing(b):
    await texts.use_shipped(b.engine, WF, ALICE)
    assert await texts.history(b.engine, WF) == []


async def test_what_an_update_shipped_is_kept_before_the_next_edit(b):
    await save(b, says("one"))
    await texts.use_shipped(b.engine, WF, ALICE)
    b.data = says("newer shipped")
    await b.restart()
    await save(b, says("two"))
    versions = await texts.history(b.engine, WF)
    assert [v["shipped"] for v in versions] == [False, True, True, False, True]
    kept = await texts.version(b.engine, WF, versions[1]["stamp"])
    assert kept["text"] == says("newer shipped")


async def test_a_text_changed_on_the_disk_is_kept_before_it_is_replaced(b):
    await save(b, says("one"))
    edited_file(b).write_text(says("by hand"))
    await save(b, says("two"), BOB)
    versions = await texts.history(b.engine, WF)
    assert [v["actor"] for v in versions] == [BOB, "", ALICE, ""]
    by_hand = await texts.version(b.engine, WF, versions[1]["stamp"])
    assert by_hand["text"] == says("by hand")


async def test_fifty_versions_are_kept(b):
    for n in range(55):
        await save(b, says(str(n)))
    versions = await texts.history(b.engine, WF)
    assert len(versions) == 50
    assert (await texts.version(b.engine, WF, versions[-1]["stamp"]))["text"] == says("5")
    folder = b.config.workspace / "brain" / "workflows" / ".history" / WF
    assert len(list(folder.iterdir())) == 100, "a text and who saved it, for each"


@pytest.mark.parametrize("stamp", ["../order-flow", "", "20260101T000000.000000Z/../x", "latest"])
async def test_a_version_that_is_no_stamp(b, stamp):
    await save(b, says("new"))
    for asked in (texts.version(b.engine, WF, stamp), texts.restore(b.engine, WF, stamp, ALICE)):
        with pytest.raises(ManifestError) as refused:
            await asked
        assert refused.value.status_code == 422


async def test_a_version_that_is_not_there(b):
    with pytest.raises(ManifestError) as refused:
        await texts.restore(b.engine, WF, "20260101T000000.000000Z", ALICE)
    assert refused.value.status_code == 404


async def test_an_earlier_version_the_engine_can_no_longer_use_is_not_restored(b):
    """Its stream was read when it was saved; the agent that needed it is gone since."""
    b.engine.streams = frozenset({"platform", "billing"})
    await save(b, SHIPPED.replace("stream: platform", "stream: billing"))
    await save(b, says("new"))
    b.engine.streams = frozenset({"platform"})
    billing = (await texts.history(b.engine, WF))[1]
    with pytest.raises(ManifestError) as refused:
        await texts.restore(b.engine, WF, billing["stamp"], ALICE)
    assert "'billing'" in str(refused.value.detail)
    assert await run(b) == "new evt"


# ─── What the page and the main agent read ───────────────────────────


async def test_it_reads_the_text_in_force_who_saved_it_and_the_shipped_one(b):
    before = await texts.read(b.engine, WF)
    assert (before["text"], before["edited"], before["newer"]) == (SHIPPED, None, False)
    await save(b, says("new"), reason="say new", written_from=before["stamp"])
    now = await texts.read(b.engine, WF)
    assert (now["text"], now["shipped"]) == (says("new"), SHIPPED)
    assert (now["edited"]["by"], now["edited"]["reason"]) == (ALICE, "say new")
    assert now["edited"]["at"]
    assert now["newer"] is False
    assert now["stamp"] != before["stamp"]


async def test_a_newer_shipped_version_is_named_beside_the_edit(b):
    await save(b, says("new"))
    b.data = says("newer shipped")
    await b.restart()
    now = await texts.read(b.engine, WF)
    assert now["newer"] is True
    assert (now["text"], now["shipped"]) == (says("new"), says("newer shipped"))
    await save(b, says("both"), BOB)
    assert (await texts.read(b.engine, WF))["newer"] is False, "saved with that one in sight"


async def test_an_edit_changed_on_the_disk_has_no_known_author(b):
    await save(b, says("new"))
    edited_file(b).write_text(says("by hand"))
    await b.restart()
    now = await texts.read(b.engine, WF)
    assert (now["text"], now["edited"]["by"]) == (says("by hand"), "")


async def test_a_tool_an_update_removed_is_named_and_the_edit_stays(b):
    tools = b.engine.runner.registry.registered_tool_names
    tools.return_value = {"create_task"}
    await save(b, says("new"))
    assert (await texts.read(b.engine, WF))["problems"] == []
    await b.restart()
    b.engine.runner.registry.registered_tool_names.return_value = {"another_tool"}
    now = await texts.read(b.engine, WF)
    assert now["text"] == says("new")
    [problem] = now["problems"]
    assert "'claim'" in problem
    assert "'create_task'" in problem


async def test_an_agent_that_does_not_exist_is_named(b):
    parallel = "  - id: ask\n    type: parallel\n    parallel_steps:\n"
    parallel += "      - {id: one, type: agent, agent_id: example-agent, message: go}\n"
    await save(b, SHIPPED + parallel)
    [problem] = [p for p in (await texts.read(b.engine, WF))["problems"] if "agent" in p]
    assert "'one'" in problem
    assert "'example-agent'" in problem


async def test_a_schedule_set_on_the_page_is_named_when_the_text_has_another(instance):
    b = instance(SCHEDULED)
    await b.engine.edits.set_schedule(WF, "30 14 * * *", "UTC", ALICE)
    [problem] = [p for p in (await texts.read(b.engine, WF))["problems"] if "schedule" in p]
    assert "30 14 * * *" in problem
