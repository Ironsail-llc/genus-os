"""The main agent reads, edits and restores a workflow for an owner or admin.

``read_workflow``, ``edit_workflow`` and ``restore_workflow`` do what Edit and
History do on the page. Who is refused, and who is offered them, is held down
for all six workflow tools in ``test_workflow_control_tools.py``; here is what an
edit asked for in the chat does, and what the model is told.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
import yaml

from robothor.engine.tests.test_operator_access import (  # noqa: F401 - fixtures
    ALICE,
    BOB,
    HERE,
    _web,
    call,
    records,
)
from robothor.engine.tests.test_operator_instructions_tools import (  # noqa: F401 - fixture
    _as_the_model_sees_it,
    registry,
)
from robothor.engine.tests.test_workflow_control_tools import (  # noqa: F401 - fixtures
    ORDERS,
    REPORT,
    _use,
    alice,
    audit,
    live,
    row_security,
)
from robothor.engine.tests.test_workflow_texts import BROKEN_AGENT
from robothor.engine.tools.dispatch import builtin_handlers
from robothor.engine.workflow import parse_workflow
from robothor.engine.workflow_registry import get_workflow_engine

READ, EDIT, RESTORE = ("read_workflow", "edit_workflow", "restore_workflow")
WHY = "The report has to wait for the figures."


def _text(workflow_id: str = REPORT) -> str:
    """The text in force."""
    texts = get_workflow_engine().texts
    return str(texts._text(workflow_id))


def _first_step(workflow_id: str = REPORT) -> str:
    return str(get_workflow_engine().get_workflow(workflow_id).steps[0].id)


def _named(step: str, workflow_id: str = REPORT) -> str:
    """The shipped text with its one step named *step*."""
    shipped = str(get_workflow_engine().texts.shipped[workflow_id].source)
    assert shipped.count("id: s\n") == 1
    return shipped.replace("id: s\n", f"id: {step}\n")


async def _edit(ctx: Any, text: Any, workflow_id: str = REPORT, **args: Any) -> dict[str, Any]:
    """Read, then save from that read, as the tools tell the model to."""
    stamp = (await _use(ctx, READ, workflow_id))["read_stamp"]
    return await _use(
        ctx, EDIT, workflow_id, **{"text": text, "reason": WHY, "read_stamp": stamp, **args}
    )


def _update(shipped: str, workflow_id: str = REPORT) -> None:
    """A newer version of the workflow's plugin is installed."""
    texts = get_workflow_engine().texts
    parsed = parse_workflow(yaml.safe_load(shipped))
    texts.shipped[workflow_id] = replace(parsed, source=shipped)


async def _back(ctx: Any, version: Any, workflow_id: str = REPORT) -> dict[str, Any]:
    """Read, then restore one of the versions that read listed."""
    stamp = (await _use(ctx, READ, workflow_id))["read_stamp"]
    return await _use(ctx, RESTORE, workflow_id, version=version, read_stamp=stamp)


# ─── Reading and editing ─────────────────────────────────────────────


async def test_an_edit_asked_for_in_the_chat_is_what_runs_next(alice, audit):  # noqa: F811
    text = _named("wait")
    said = await _edit(alice, text)
    assert "error" not in said
    assert (_first_step(), _text()) == ("wait", text)
    assert said["edited"] == {
        "by": "Alice",
        "at": get_workflow_engine().texts.edits[REPORT].mark.at,
        "reason": WHY,
    }
    assert said["schedule"]["cron"] == "0 6 * * *", "it says when it runs next"
    [row] = audit
    assert (row["event_type"], row["action"]) == ("workflow.edit", REPORT)
    assert (row["actor"], row["tenant_id"]) == (ALICE, HERE)
    assert row["details"] == {"workflow_id": REPORT, "run_id": alice.run_id, "chars": len(text)}


async def test_a_workflow_nobody_edited_reads_as_it_shipped(alice, audit):  # noqa: F811
    read = await _use(alice, READ, REPORT)
    assert read["text"] == _text()
    assert (read["edited"], read["newer_shipped"], read["earlier_versions"]) == (None, False, [])
    assert (read["locked"], read["problems"]) == ("", [])
    assert "error" not in read
    assert audit == [], "reading changes nothing"


async def test_a_read_says_who_changed_it_and_what_there_was(
    alice,  # noqa: F811
    records,  # noqa: F811
    call,  # noqa: F811
):
    records.account(BOB, "owner", display_name="Bob")
    shipped = _text()
    await _edit(alice, _named("wait"))
    await _edit(call(_web(BOB)), _named("ask"), reason="Bob asks first.")

    read = await _use(alice, READ, REPORT)

    assert (read["text"], read["edited"]["by"]) == (_named("ask"), "Bob")
    assert read["edited"]["reason"] == "Bob asks first."
    first, before = read["earlier_versions"]
    assert (first["saved_by"], first["reason"], first["shipped"]) == ("Alice", WHY, False)
    assert (first["characters"], first["saved_at"][:2]) == (len(_named("wait")), "20")
    assert (before["shipped"], before["characters"]) == (True, len(shipped))
    assert "shipped" in before["saved_by"], "nobody saved that one"
    assert ALICE not in json.dumps(read) and BOB not in json.dumps(read), "names, not accounts"


async def test_a_read_lists_the_recent_versions_only(alice):  # noqa: F811
    for number in range(13):
        assert "error" not in await _edit(alice, _named(f"step-{number}"))
    earlier = (await _use(alice, READ, REPORT))["earlier_versions"]
    assert len(earlier) == 10
    newest = await get_workflow_engine().texts.version(REPORT, earlier[0]["version"])
    assert newest["text"] == _named("step-11")


async def test_an_edit_and_a_pause_do_not_undo_each_other(alice):  # noqa: F811
    await _use(alice, "pause_workflow", REPORT)
    said = await _edit(alice, _named("wait"))
    assert said["paused"]["by"] == "Alice", "it says that nothing runs until it is resumed"
    resumed = await _use(alice, "resume_workflow", REPORT)
    assert resumed["edited"]["by"] == "Alice"
    assert _first_step() == "wait"


async def test_a_newer_shipped_version_under_an_edit_is_said(alice):  # noqa: F811
    edited = _named("wait")
    await _edit(alice, edited)
    read = await _use(alice, READ, REPORT)
    assert (read["newer_shipped"], "note" in read) == (False, False)
    _update(_named("newer"))
    read = await _use(alice, READ, REPORT)
    assert (read["newer_shipped"], read["text"]) == (True, edited)
    assert f'{RESTORE} with version "shipped"' in read["note"], "it says how to take that one"


async def test_what_will_fail_when_it_runs_is_said_with_the_edit(alice):  # noqa: F811
    text = _named("s").replace("type: noop", "type: tool\n  tool_name: no_such_tool")
    said = await _edit(alice, text)
    assert "error" not in said, "it loads, and the tool may come with the next plugin"
    [problem] = said["problems"]
    assert "no_such_tool" in problem
    assert (await _use(alice, READ, REPORT))["problems"] == [problem]


@pytest.mark.parametrize("mode", ["observe", "enforce"])
async def test_a_workflow_whose_agent_s_manifest_is_broken_can_be_changed(
    alice,  # noqa: F811
    audit,  # noqa: F811
    monkeypatch,
    mode,
):
    """Pointing the step at another agent is the likely reason to open it."""
    monkeypatch.setenv("ROBOTHOR_MANIFEST_SCHEMA_MODE", mode)
    manifests = get_workflow_engine().config.manifest_dir
    (manifests / "example-agent.yaml").write_text(BROKEN_AGENT)
    asks = _named("ask").replace(
        "type: noop", "type: agent\n  agent_id: example-agent\n  message: go"
    )

    said = await _edit(alice, asks)

    assert "error" not in said, "the change was made"
    [problem] = said["problems"]
    assert "'example-agent'" in problem
    assert "does not load" in problem
    read = await _use(alice, READ, REPORT)
    assert (read["text"], read["problems"]) == (asks, [problem])
    assert (await _edit(alice, _named("wait")))["problems"] == []
    broken = (await _use(alice, READ, REPORT))["earlier_versions"][0]["version"]
    back = await _back(alice, broken)
    assert (back["text"], back["problems"]) == (asks, [problem])
    made = ["workflow.edit", "workflow.edit", "workflow.restore"]
    assert [row["event_type"] for row in audit] == made


async def test_a_fault_in_an_edit_that_an_older_engine_took_is_said(alice):  # noqa: F811
    """The workflow runs on (``test_workflow_text_events``)."""
    engine = get_workflow_engine()
    text = _named("wait").replace("type: noop", "type: noop\n  on_failure: stop")
    file = engine.config.workspace / "brain" / "workflows" / f"{REPORT}.yaml"
    file.parent.mkdir(parents=True)
    file.write_text(text)
    engine.load_workflows(engine.config.workspace / "docs" / "workflows")

    read = await _use(alice, READ, REPORT)

    assert (read["text"], read["paused"]) == (text, None)
    [problem] = read["problems"]
    assert problem.startswith("Line ")
    assert "abort or skip" in problem


async def test_a_text_changed_on_disk_has_no_persons_name(alice):  # noqa: F811
    from robothor.engine.workflow_edits import Mark
    from robothor.engine.workflow_texts import Edit

    texts = get_workflow_engine().texts
    texts.edits[REPORT] = Edit(_named("wait"), Mark("", "2026-01-01T00:00:00+00:00"))
    read = await _use(alice, READ, REPORT)
    assert read["edited"]["by"] == "changed outside Genus"


# ─── Refused, with the reason ────────────────────────────────────────


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (lambda text: text.replace("steps:", "steps"), "line 2"),
        (lambda text: text.replace(REPORT, "daily-report"), "the id has to stay"),
        (
            lambda text: (
                text[: text.index("triggers:")]
                + "triggers: [{type: hook, stream: elsewhere, event_type: elsewhere.done}]\n"
            ),
            "does not listen to 'elsewhere'",
        ),
        (lambda text: text.replace("0 6 * * *", "0 25 * * *"), "schedule"),
        (lambda text: text.replace("type: noop", "type: noop\n  next: later"), "'later'"),
        (lambda text: text, "in force now"),
        (lambda text: text.replace("\n", "\r\n"), "in force now"),
        (lambda text: "", "text"),
        (lambda text: "  \n", "text"),
        (lambda text: None, "text"),
        (lambda text: {"id": REPORT}, "text"),
    ],
)
async def test_a_text_that_cannot_be_used_is_refused_and_changes_nothing(
    alice,  # noqa: F811
    audit,  # noqa: F811
    tmp_path,
    change,
    says,
):
    before = _text()
    said = await _edit(alice, change(before))
    assert says in said["error"]
    assert "{'msg'" not in said["error"], "words, not a data structure"
    assert (_text(), _first_step()) == (before, "s")
    assert not (tmp_path / "brain").exists()
    assert audit == []


@pytest.mark.parametrize("reason", ["", "  ", None, 5])
async def test_an_edit_without_a_reason_is_refused(alice, audit, reason):  # noqa: F811
    said = await _edit(alice, _named("wait"), reason=reason)
    assert "reason" in said["error"]
    assert (_first_step(), audit) == ("s", [])


async def test_a_change_is_refused_when_the_text_changed_since_it_was_read(
    alice,  # noqa: F811
    audit,  # noqa: F811
):
    await _edit(alice, _named("wait"))
    read = await _use(alice, READ, REPORT)
    shipped = read["earlier_versions"][0]["version"]
    await get_workflow_engine().texts.save(REPORT, _named("ask"), BOB)  # on the page
    written = len(audit)
    for tool, args in (
        (EDIT, {"text": _named("late"), "reason": WHY}),
        (RESTORE, {"version": shipped}),
        (RESTORE, {"version": "shipped"}),
    ):
        for stamp in (read["read_stamp"], None, "", "latest", 5):
            said = await _use(alice, tool, REPORT, read_stamp=stamp, **args)
            assert "read it again" in said["error"], (tool, stamp)
    assert (_first_step(), len(audit)) == ("ask", written)
    # What it is told to do works.
    assert "error" not in await _edit(alice, _named("late"))


async def test_a_workflow_nobody_can_change_here_says_so(alice, live, audit):  # noqa: F811
    del live.workflow_engine.texts.shipped[REPORT]  # one the deployment sets
    read = await _use(alice, READ, REPORT)
    assert "the deployment sets this workflow" in read["locked"]
    said = await _use(alice, EDIT, REPORT, text="id: x", reason=WHY, read_stamp=read["read_stamp"])
    assert "the deployment sets this workflow" in said["error"]
    assert audit == []


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("# PORTAL_PASSWORD=abcdefgh12345678", "abcdefgh12345678"),
        ("# The Wi-Fi password: Guest_2026", "Guest_2026"),
    ],
)
async def test_a_text_the_model_is_not_shown_whole_is_not_given_to_it_to_rewrite(
    alice,  # noqa: F811
    line,
    secret,
):
    """Written back as a whole, the blank would replace what was there."""
    text = f"{_text()}{line}\n"
    assert secret not in _as_the_model_sees_it(text)
    await get_workflow_engine().texts.save(REPORT, text, ALICE)

    read = await _use(alice, READ, REPORT)

    assert "read_stamp" not in read
    assert "password" in read["error"] and "Automations" in read["error"]
    assert secret not in json.dumps(read)
    # An ordinary text reaches the model as it is.
    shown = await _use(alice, READ, ORDERS)
    assert _as_the_model_sees_it(shown) == shown


# ─── Undoing a change ────────────────────────────────────────────────


async def test_a_wrong_change_is_undone_by_asking(alice, audit):  # noqa: F811
    await _edit(alice, _named("right"))
    await _edit(alice, _named("wrong"))
    earlier = (await _use(alice, READ, REPORT))["earlier_versions"][0]

    back = await _back(alice, earlier["version"])

    assert "error" not in back
    assert back["text"] == _text() == _named("right"), "it can say what is in force again"
    assert back["edited"]["by"] == "Alice"
    row = audit[-1]
    assert (row["event_type"], row["action"]) == ("workflow.restore", REPORT)
    assert row["details"] == {
        "workflow_id": REPORT,
        "run_id": alice.run_id,
        "version": earlier["version"],
    }
    # Undone as well: what was in force until now is the version before.
    newest = (await _use(alice, READ, REPORT))["earlier_versions"][0]
    assert newest["characters"] == len(_named("wrong"))


async def test_the_first_change_can_be_undone_too(alice):  # noqa: F811
    shipped = _text()
    await _edit(alice, _named("wait"))
    [first] = (await _use(alice, READ, REPORT))["earlier_versions"]
    back = await _back(alice, first["version"])
    assert (back["text"], back["edited"]) == (shipped, None), "the next update reaches it again"
    assert _first_step() == "s"


async def test_the_version_that_shipped_last_is_taken_by_asking(alice, audit):  # noqa: F811
    """Also after going back to what shipped before the update."""
    newer = _named("newer")
    await _edit(alice, _named("wait"))
    _update(newer)
    [first] = (await _use(alice, READ, REPORT))["earlier_versions"]
    await _back(alice, first["version"])
    read = await _use(alice, READ, REPORT)
    assert (_first_step(), read["newer_shipped"]) == ("s", True)

    back = await _back(alice, "shipped")

    assert "error" not in back
    assert (back["text"], back["edited"]) == (newer, None)
    assert (back["newer_shipped"], _first_step()) == (False, "newer")
    row = audit[-1]
    assert (row["event_type"], row["action"]) == ("workflow.use_shipped", REPORT)
    assert row["details"] == {"workflow_id": REPORT, "run_id": alice.run_id}


async def test_the_shipped_version_when_it_is_in_force_changes_nothing(alice, audit):  # noqa: F811
    said = await _back(alice, "shipped")
    assert "in force now" in said["error"]
    assert (await get_workflow_engine().texts.history(REPORT), audit) == ([], [])


async def test_restoring_the_text_in_force_is_said_to_undo_nothing(alice, audit):  # noqa: F811
    await _edit(alice, _named("wait"))
    [newest, _shipped] = await get_workflow_engine().texts.history(REPORT)
    written = len(audit)
    said = await _back(alice, newest["stamp"])
    assert "in force now" in said["error"]
    assert len(await get_workflow_engine().texts.history(REPORT)) == 2
    assert len(audit) == written


@pytest.mark.parametrize(
    "version",
    ["20260101T000000.000000Z", "../order-flow", "20260101T000000.000000Z/../../x", "", None, 5],
)
async def test_a_version_that_does_not_exist_is_refused(alice, audit, version):  # noqa: F811
    await _edit(alice, _named("wait"))
    written = len(audit)
    assert "version" in (await _back(alice, version))["error"]
    assert (_first_step(), len(audit)) == ("wait", written)


# ─── What the model is told ──────────────────────────────────────────


def test_the_tools_say_how_an_edit_is_made(registry):  # noqa: F811
    def told(tool: str) -> str:
        return str(registry.get_schema(tool)["function"]["description"])

    for tool in (EDIT, RESTORE):
        assert READ in told(tool)
        assert "History" in told(tool) or "history" in told(tool)
    assert "whole" in told(EDIT)
    parameters = registry.get_schema(EDIT)["function"]["parameters"]
    assert parameters["required"] == ["workflow_id", "text", "reason", "read_stamp"]
    parameters = registry.get_schema(RESTORE)["function"]["parameters"]
    assert parameters["required"] == ["workflow_id", "version", "read_stamp"]
    assert '"shipped"' in parameters["properties"]["version"]["description"]


async def test_who_changed_it_is_read_off_the_event_loop(alice, monkeypatch):  # noqa: F811
    import asyncio

    from robothor.engine import workflow_control

    real, on_the_loop = workflow_control.named, []

    def named(rows: Any) -> Any:
        try:
            asyncio.get_running_loop()
            on_the_loop.append(rows)
        except RuntimeError:
            pass
        return real(rows)

    monkeypatch.setattr(workflow_control, "named", named)
    await _edit(alice, _named("wait"))
    assert "error" not in await _use(alice, READ, REPORT)
    assert on_the_loop == []


def test_they_are_the_engines_own_tools():
    assert {READ, EDIT, RESTORE} <= set(builtin_handlers())
