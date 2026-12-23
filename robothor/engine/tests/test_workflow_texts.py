"""An admin's edit of a workflow: what a save takes, refuses and keeps.

What an edit does to runs and to events that wait: ``test_workflow_text_events.py``.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from robothor.engine import workflow_faults
from robothor.engine import workflow_texts as texts
from robothor.engine.manifest_store import ManifestError
from robothor.engine.tests.test_workflow_burst_drain import GROUP, STREAM, virtual_time
from robothor.engine.tests.test_workflow_pause import ALICE, BOB, WF, Instance, Kept
from robothor.engine.workflow import (
    WorkflowEngine,
    _eval_condition,
    _render_template,
    parse_workflow,
    render_concurrency_key,
)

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

#: The schema refuses this manifest where it is enforced, and no engine can read it: the
#: iterations are in words.
BROKEN_AGENT = """\
id: example-agent
name: Example
description: An example
version: "2026-01-01"
department: operations
heartbeat:
  cron: "0 * * * *"
  max_iterations: many
"""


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
    await b.engine.texts.save(WF, text, by, **kw)


async def read(b: Instance) -> dict[str, Any]:
    return await b.engine.texts.document(WF)


async def history(b: Instance) -> list[dict[str, Any]]:
    return await b.engine.texts.history(WF)


async def text_of(b: Instance, row: dict[str, Any]) -> str:
    return (await b.engine.texts.version(WF, row["stamp"]))["text"]


async def run(b: Instance) -> str:
    """Which text the next run uses, by what its step says."""
    await b.engine.execute(WF, trigger_type="cron", initial_context={"event": {"id": "evt"}})
    return b.handled()[-1]


async def arrives(b: Instance, n: int, payload: dict[str, Any]) -> None:
    event = {"type": "platform.order.created", "id": f"evt-{n}", "payload": json.dumps(payload)}
    data = {key.encode(): value.encode() for key, value in event.items()}
    await b.hooks._dispatch(STREAM, f"{n}-1".encode(), data, b.redis, GROUP)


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
    before = await read(b)
    assert before["text"] == says("new")
    await b.restart()
    assert (await read(b))["read_stamp"] == before["read_stamp"]


async def test_a_text_that_changes_nothing_is_no_version(b):
    await save(b, SHIPPED)
    assert await history(b) == []
    await save(b, says("new"))
    await save(b, says("new"), BOB)
    assert [row["actor"] for row in await history(b)] == [ALICE, ""]


async def test_a_save_of_the_shipped_text_takes_the_edit_away(b):
    await save(b, says("new"))
    await save(b, SHIPPED, BOB)
    assert not edited_file(b).exists(), "so updates reach it again"
    newest = (await history(b))[0]
    assert (newest["actor"], newest["shipped"], newest["in_force"]) == (BOB, True, True)
    assert (await read(b))["edited"] is False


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
    [said] = refused.value.detail
    if line == 13:  # still YAML: the step's arguments are a word now
        assert (said["line"], "'claim'" in said["msg"]) == (None, True)
    else:
        assert said["line"] == line
        assert said["msg"].startswith(f"line {line}: ")


FIRST_STEP = SHIPPED.index("  - id: claim")
REFUSED = {
    "nothing": ("", "settings"),
    "only words": ("just words\n", "settings"),
    "a list": ("- id: order-flow\n", "settings"),
    "a tab": (SHIPPED.replace("    type: tool", "\ttype: tool"), "line 10"),
    "a character no text has": (SHIPPED + "# \x07\n", "line 14"),
    "a quote that never ends": (SHIPPED.replace("Order flow", "'Order flow"), "line 2"),
    "a step at the wrong depth": (SHIPPED.replace("    type: tool", "   type: tool"), "line 10"),
    "steps that are no list": (SHIPPED[:FIRST_STEP].rstrip() + " later\n", "steps"),
    "a step that is a word": (SHIPPED + "  - later\n", "steps"),
    "triggers that are no list": (
        SHIPPED.replace("triggers:", "triggers: later\nold:"),
        "triggers",
    ),
    "a step without an id": (SHIPPED.replace("- id: claim\n    type", "- type"), "id"),
    "an unknown kind of step": (SHIPPED.replace("type: tool", "type: teleport"), "teleport"),
    "the same step twice": (SHIPPED + SHIPPED[FIRST_STEP:], "duplicate step id 'claim'"),
    "a setting of another shape": (SHIPPED + "delivery: later\n", "shape"),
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
    [said] = refused.value.detail
    assert words in said["msg"]
    assert said["line"] == (int(words.removeprefix("line ")) if words.startswith("line ") else None)
    assert b.engine.get_workflow(WF) is before
    assert not (b.config.workspace / "brain").exists()


FLOW = """\
id: order-flow
name: Order flow
timeout_seconds: 900
triggers:
  - type: hook
    stream: platform
    event_type: platform.order.created
    match: {kind: new}
  - type: cron
    cron: "0 6 * * *"
  - type: manual
steps:
  - id: look
    type: condition
    input: "{{ event.kind }}"
    branches:
      - when: value == 'gift'
        goto: ask
      - otherwise: true
        goto: tell
  - id: ask
    type: approval
    prompt: Send it?
    approval_timeout_hours: 1.5
    on_reject: tell
    next: claim
  - id: claim
    type: tool
    tool_name: create_task
    on_failure: skip
    retry_count: 1
  - id: tell
    type: parallel
    max_concurrent: 2
    parallel_steps:
      - id: one
        type: tool
        tool_name: create_task
        on_failure: "abort"
      - id: two
        type: agent
        agent_id: example-agent
        message: "From {{ event.payload['from'] or 'nobody' }}: {{ steps.claim.output_text }}"
"""
BRANCHES = FLOW[FLOW.index("branches:") : FLOW.index("  - id: ask")].rstrip()
GIFT, OTHER = "- when: value == 'gift'\n        goto: ask", "- otherwise: true\n        goto: tell"
#: What FLOW says, what is there instead, and what the refusal names. The engine
#: takes each of these from a file, and then does something else or fails.
OTHERWISE = {
    "a goto to no step": ("goto: ask", "goto: aks", "goto names the step 'aks'"),
    "a goto into a parallel step": ("goto: tell", "goto: one", "goto names the step 'one'"),
    "a goto that is a list": ("goto: ask", "goto: [ask]", "goto names the step ['ask']"),
    "a no that leads to no step": ("on_reject: tell", "on_reject: tel", "on_reject names the step"),
    "a next that is no step": ("next: claim", "next: end", "next names the step 'end'"),
    "an unknown word on failure": ("on_failure: skip", "on_failure: stop", "abort or skip"),
    "no word on failure": ("on_failure: skip", "on_failure:", "abort or skip"),
    "the same inside a parallel step": ('on_failure: "abort"', "on_failure: fail", "abort or skip"),
    "a step that does not say its type": (
        "- id: ask\n    type: approval",
        "- id: ask\n    kind: approval",
        "'ask' has no type",
    ),
    "a condition nobody can read": ("when: value == 'gift'", "when: value = 'gift'", "when has to"),
    "a condition on nothing there is": (
        "when: value == 'gift'",
        "when: kind == 'gift'",
        "when has to",
    ),
    "a condition with a call there is not": (
        "when: value == 'gift'",
        "when: value.lower() == 'gift'",
        "when has to",
    ),
    "a condition that is a yes": ("when: value == 'gift'", "when: yes", "when has to"),
    "a condition on a number": ("when: value == 'gift'", "when: value != 3", "when has to"),
    "a condition on a field of a text": (
        "when: value == 'gift'",
        "when: value['kind'] == 'gift'",
        "when has to",
    ),
    "a branch without its condition": (GIFT, "- goto: ask", "when has to"),
    "a condition step without branches": (
        f'- id: look\n    type: condition\n    input: "{{{{ event.kind }}}}"\n    {BRANCHES}',
        '- id: look\n    type: condition\n    input: "{{ event.kind }}"\n    branches: []',
        "needs the setting branches",
    ),
    "a condition after which nothing differs": (
        BRANCHES,
        f"branches:\n      {GIFT}",
        "whatever value is, the run goes on with 'ask'",
    ),
    "a branch with its otherwise beside the when": (
        GIFT,
        "- {when: value == 'gift', goto: ask, otherwise: tell}",
        "{otherwise: true, goto: tell}",
    ),
    "an otherwise that names the step": (
        OTHER,
        "- otherwise: tell",
        "{otherwise: true, goto: tell}",
    ),
    "an otherwise that goes nowhere": (OTHER, "- otherwise: true", "{otherwise: true, goto: "),
    "an otherwise that is a no": (OTHER, "- {otherwise: false, goto: tell}", "{otherwise: true,"),
    "an otherwise before a when": (
        f"{GIFT}\n      {OTHER}",
        f"{OTHER}\n      {GIFT}",
        "{otherwise: true, goto: tell}",
    ),
    "a tool step that names no tool": (
        "- id: claim\n    type: tool\n    tool_name: create_task",
        "- id: claim\n    type: tool",
        "needs the setting tool_name",
    ),
    "an unknown trigger": ("type: hook", "type: event", "cron, hook or manual"),
    "a hook that names no event": (
        "type: hook\n    stream: platform\n    event_type: platform.order.created",
        "type: hook\n    stream: platform",
        "needs the setting event_type",
    ),
    "a hook that names no stream": (
        "type: hook\n    stream: platform",
        "type: hook",
        "setting stream",
    ),
    "a cron without a schedule": (
        'type: cron\n    cron: "0 6 * * *"',
        "type: cron",
        "needs the setting cron",
    ),
    "a match that is a word": ("match: {kind: new}", "match: new", "match has to"),
    "a match on a field as a template names it": (
        "match: {kind: new}",
        "match: {event.payload.kind: new}",
        "no event has 'event.payload.kind': write kind",
    ),
    "a match on a field in braces": (
        "match: {kind: new}",
        'match: {"{{ event.payload.order.kind }}": new}',
        "match looks in the payload itself",
    ),
    "a time with a unit": (
        "timeout_seconds: 900",
        "timeout_seconds: 15m",
        "timeout_seconds has to",
    ),
    "a time in quotes": ("timeout_seconds: 900", 'timeout_seconds: "900"', "without quotes"),
    "an empty time": ("timeout_seconds: 900", "timeout_seconds:", "timeout_seconds has to"),
    "no time at all": ("timeout_seconds: 900", "timeout_seconds: 0", "from 1 up"),
    "a yes for a time": ("timeout_seconds: 900", "timeout_seconds: yes", "timeout_seconds has to"),
    "hours with a unit": ("hours: 1.5", "hours: 2d", "approval_timeout_hours has to"),
    "retries in words": ("retry_count: 1", "retry_count: once", "retry_count has to"),
    "fewer retries than none": ("retry_count: 1", "retry_count: -1", "a whole number from 0 up"),
    "a limit in quotes": ("max_concurrent: 2", 'max_concurrent: "2"', "max_concurrent has to"),
    # A setting that nobody reads.
    "one the workflow does not have": (
        "timeout_seconds: 900",
        "timeout: 900",
        "no setting 'timeout'",
    ),
    "one that YAML takes for a yes": ("timeout_seconds: 900", "on: {kind: new}", "no setting 'on'"),
    "one a trigger does not have": (
        "match: {kind: new}",
        "filter: {kind: new}",
        "setting 'filter'",
    ),
    "one of another trigger": (
        "- type: manual",
        '- {type: manual, cron: "0 7 * * *"}',
        "a trigger of type manual has no setting 'cron'",
    ),
    "one a step does not have": ("retry_count: 1", "retries: 1", "no setting 'retries'"),
    "one of another type of step": (
        "retry_count: 1",
        "message: go",
        "a step of type tool has no setting 'message'",
    ),
    "one of another type inside a parallel step": (
        'on_failure: "abort"',
        "message: go",
        "a step of type tool has no setting 'message'",
    ),
    "a next where all run at once": (
        'on_failure: "abort"',
        "next: claim",
        "inside a parallel step has no setting 'next'",
    ),
    "one a branch does not have": ("goto: ask", "then: ask", "a branch has no setting 'then'"),
    "a when on a step": ("retry_count: 1", "when: value == 'gift'", "type: condition"),
    "an if on a step": ("retry_count: 1", "if: value == 'gift'", "type: condition"),
    "a condition on a step": ("retry_count: 1", "condition: value == 'gift'", "type: condition"),
    "a when inside a parallel step": (
        'on_failure: "abort"',
        "when: value",
        "out of parallel_steps",
    ),
    "one that is there twice": (
        "retry_count: 1",
        "on_failure: skip",
        "'on_failure' is there twice",
    ),
    "an argument that is there twice": (
        "retry_count: 1",
        "tool_args: {ref: 1, to: {name: 1, name: 2}}",
        "'name' is there twice",
    ),
    # A name that is no text.
    "a workflow's name that is a list": (
        "name: Order flow",
        "name: [Order flow]",
        "name has to be a text",
    ),
    "a tool that is a list": (
        "tool_name: create_task\n    on_failure",
        "tool_name: [create_task]\n    on_failure",
        "tool_name has to be a text",
    ),
    "an agent that is a list": (
        "agent_id: example-agent",
        "agent_id: [example-agent]",
        "agent_id has to be a text",
    ),
    "an event that is a list": (
        "event_type: platform.order.created",
        "event_type: [platform.order.created]",
        "event_type has to be a text",
    ),
    "a stream that is a list": (
        "stream: platform\n",
        "stream: [platform]\n",
        "stream has to be a text",
    ),
    # A trigger that no event fits.
    "a star for an event": (
        "event_type: platform.order.created",
        "event_type: platform.order.*",
        "one trigger for each type",
    ),
    "two events with a comma": (
        "event_type: platform.order.created",
        "event_type: platform.order.created, platform.order.paid",
        "one trigger for each type",
    ),
    "two events with a word between": (
        "event_type: platform.order.created",
        "event_type: platform.order.created or platform.order.paid",
        "one trigger for each type",
    ),
    "two events with a line between": (
        "event_type: platform.order.created",
        "event_type: platform.order.created|platform.order.paid",
        "one trigger for each type",
    ),
    "an event with a blank after it": (
        "event_type: platform.order.created",
        'event_type: "platform.order.created "',
        "'platform.order.created '",
    ),
    "a prompt that is a number": ("prompt: Send it?", "prompt: 5", "prompt has to be a text"),
    "a message that is empty": (
        "message: \"From {{ event.payload['from'] or 'nobody' }}: {{ steps.claim.output_text }}\"",
        "message:",
        "message has to be a text",
    ),
    # A {{ … }} that would stay in the text as it is.
    "a field that is a word of the language": (
        "prompt: Send it?",
        'prompt: "To {{ event.payload.from }}?"',
        "write {{ event.payload['from'] }}",
    ),
    "a field with a hyphen": (
        "prompt: Send it?",
        'prompt: "To {{ event.payload.sent-by }}?"',
        "write {{ event.payload['sent-by'] }}",
    ),
    "a name the engine does not give": (
        "prompt: Send it?",
        'prompt: "{{ trigger.body }}"',
        "cannot work out {{ trigger.body }}",
    ),
    "a filter": ("prompt: Send it?", 'prompt: "{{ event.id | upper }}"', "cannot work out"),
    "a call": ("prompt: Send it?", 'prompt: "{{ event.id.upper() }}"', "cannot work out"),
    "a private field": ("prompt: Send it?", 'prompt: "{{ event.__class__ }}"', "cannot work out"),
    "a step that is not there": (
        "prompt: Send it?",
        'prompt: "{{ steps.clam.output_text }}"',
        "there is no step 'clam'",
    ),
    "a step in brackets that is not there": (
        "prompt: Send it?",
        "prompt: \"{{ len(steps['clam'].output_text) }}\"",
        "there is no step 'clam'",
    ),
    "a step's output": (
        "prompt: Send it?",
        'prompt: "{{ steps.claim.output }}"',
        "a field of its answer is tool_output.<name>",
    ),
    "a step's result in brackets": (
        "prompt: Send it?",
        "prompt: \"{{ steps['claim']['result'].from }}\"",
        "keeps of a step only status, output_text, ",
    ),
    "a field of a step's answer at once": (
        "prompt: Send it?",
        'prompt: "{{ steps.claim.ref or 1 }}"',
        "{{ steps.claim.ref or 1 }} never has a value",
    ),
    "a tag of other templates about the event": (
        "prompt: Send it?",
        'prompt: "{{ if event.id }}Send it?{{ end }}"',
        "it knows event and steps",
    ),
    "a field of the payload with a dot before it": (
        "prompt: Send it?",
        'prompt: "{{ .payload.kind }}"',
        "it knows event and steps",
    ),
    "a field of the event as another system has it": (
        "prompt: Send it?",
        'prompt: "{{ $json.kind }}"',
        "it knows event and steps",
    ),
    "a condition on a field with a dot before it": (
        'input: "{{ event.kind }}"',
        'input: "{{ .kind }}"',
        "cannot work out {{ .kind }}",
    ),
    "a block of other templates": (
        "prompt: Send it?",
        'prompt: "{% if event.id %}Send it?{% endif %}"',
        "write {{ event.payload.total > 10 and 'many' or 'few' }}",
    ),
    "one over two lines": (
        "prompt: Send it?",
        "prompt: |\n      {{ event.id\n      or 1 }}",
        "on one line",
    ),
    "one that does not close": ("prompt: Send it?", 'prompt: "{{ event.id }"', "on one line"),
    "one in an argument": (
        "retry_count: 1",
        'tool_args: {ref: "{{ event.payload.class }}"}',
        "write {{ event.payload['class'] }}",
    ),
    "one in a list": (
        "retry_count: 1",
        'tool_args: {refs: ["{{ event.id }}"]}',
        "inside a list or a mapping",
    ),
    "one in a mapping": (
        "retry_count: 1",
        'tool_args: {to: {ref: "{{ event.id }}"}}',
        "inside a list or a mapping",
    ),
    "one that a condition looks at": (
        'input: "{{ event.kind }}"',
        'input: "{{ kind }}"',
        "cannot work out {{ kind }}",
    ),
    "an input without braces": (
        'input: "{{ event.kind }}"',
        "input: event.kind == 'gift'",
        "write {{ event.kind == 'gift' }}",
    ),
    "an expression without braces": (
        "type: tool\n    tool_name: create_task\n    on_failure: skip",
        "expression: event.payload.from\n    type: transform\n    on_failure: skip",
        "write {{ event.payload['from'] }}",
    ),
    "a condition without an input": (
        '- id: look\n    type: condition\n    input: "{{ event.kind }}"',
        "- id: look\n    type: condition",
        "input: '{{ event.payload.kind }}'",
    ),
    "a condition with an empty input": (
        'input: "{{ event.kind }}"',
        'input: ""',
        "input: '{{ event.payload.kind }}'",
    ),
    # A key without a value: each run fails, and its event is not tried again.
    "a key with a field that is a word of the language": (
        "timeout_seconds: 900",
        'concurrency_key: "{{ event.payload.from }}"',
        "write {{ event.payload['from'] }}",
    ),
    "a number for a step's name": ("id: look", "id: 3", "id has to be a text"),
    "a step without a name": ("id: look", "id:", "id has to be a text"),
    "a number for a name inside a parallel step": ("id: one", "id: 1", "id has to be a text"),
    "a key with a filter": (
        "timeout_seconds: 900",
        'concurrency_key: "{{ event.payload.name | lower }}"',
        "cannot work out {{ event.payload.name | lower }}",
    ),
    "a key with a name the engine does not give": (
        "timeout_seconds: 900",
        'concurrency_key: "order {{ case_id }}"',
        "cannot work out {{ case_id }}",
    ),
    "a key with what a step says": (
        "timeout_seconds: 900",
        'concurrency_key: "{{ steps.look.output_text }}"',
        "before the first step",
    ),
}


def _line_of(part: str) -> int:
    assert FLOW.count(part) == 1
    return FLOW[: FLOW.index(part)].count("\n") + 1


async def test_a_text_that_uses_all_of_it_rightly_is_saved(b):
    await save(b, FLOW)
    now = await read(b)
    assert now["text"] == FLOW
    assert not [said for said in now["problems"] if said.startswith("Line")]


@pytest.mark.parametrize(("right", "wrong", "words"), OTHERWISE.values(), ids=OTHERWISE)
async def test_a_text_that_would_run_otherwise_than_it_says_is_refused(b, right, wrong, words):
    with pytest.raises(ManifestError) as refused:
        await save(b, FLOW.replace(right, wrong))
    assert refused.value.status_code == 422
    [said] = refused.value.detail
    assert words in said["msg"]
    assert said["msg"].startswith(f"line {_line_of(right)}: ")
    assert said["line"] == _line_of(right)
    assert await run(b) == "evt", "the shipped text is still in force"


@pytest.mark.parametrize(("right", "wrong", "words"), OTHERWISE.values(), ids=OTHERWISE)
async def test_a_shipped_file_with_the_same_fault_loads_as_before(instance, right, wrong, words):
    """A workflow that runs is not held for it: the page says it beside the text."""
    text = FLOW.replace(right, wrong)
    b = instance(text)
    assert b.engine.get_workflow(WF) == replace(parse_workflow(yaml.safe_load(text)), source=text)
    assert b.engine.edits.paused(WF) is None
    now = await read(b)
    assert (now["edited"], now["error"], now["locked"]) == (False, None, "")
    [said] = [said for said in now["problems"] if words in said]
    assert said.startswith(f"Line {_line_of(right)}: ")


@pytest.mark.parametrize(
    ("when", "works"),
    [
        ("value == 'gift' or value == 'sample'", True),
        ("value in ['gift', 'sample']", True),
        ("value not in ('sample', 'other')", True),
        ("not value", True),
        ("value[0] == 'g' and value != ''", True),
        ("len(value) % 2 == 0", True),
        ("3 < int(value) <= 12", True),
        ("-float(value) < 1.5", True),
        ("str(int(value) + 1) == '13'", True),
        ("value is not None and value != ''", True),
        ("value != None and value != 'no'", True),
        ("value is None or value == ''", True),
        ("value == None or value == ''", True),
        ("value != 'no' and (value != '' and value is not None)", True),
        ("value['kind'] == 'gift'", False),
        ("value in {'gift', 'sample'}", False),
        ("value[:4] == 'gift'", False),
        ("'gift' if value else ''", False),
        ("f'{value}!' == 'gift!'", False),
        ("value.startswith('gift')", False),
        ("value.kind == 'gift'", False),
        ("any(v == 'g' for v in value)", False),
        ("value == 'gift' && value", False),
        ("int(value, base=16) == 18", False),
        ("value('gift')", False),
        ("value == 12", False),
        ("3 < value", False),
        ("value is True", False),
        ("value is None", False),
        ("value == None and value == 'gift'", False),
    ],
)
async def test_a_condition_that_is_never_true_is_refused(b, when, works):
    """``value`` is always a text, and what the evaluator fails on is false."""
    assert any(_eval_condition(when, value) for value in ("gift", "12", "")) is works
    text = FLOW.replace("value == 'gift'", json.dumps(when))
    if works:
        await save(b, text)
        return
    with pytest.raises(ManifestError) as refused:
        await save(b, text)
    [said] = refused.value.detail
    assert "when has to" in said["msg"]


@pytest.mark.parametrize(
    "when",
    ["value is not None", "value != None or value == 'gift'", "value != None and value != None"],
)
async def test_a_condition_that_a_look_at_none_decides_is_refused(b, when):
    """It is true for every text."""
    assert all(_eval_condition(when, value) for value in ("gift", "12", ""))
    with pytest.raises(ManifestError) as refused:
        await save(b, FLOW.replace("value == 'gift'", json.dumps(when)))
    [said] = refused.value.detail
    assert "when has to" in said["msg"]


#: An event that has each field the templates below ask for, but for ``nick``.
EVENT = {
    "id": "evt",
    "payload": {"name": "Bob", "from": "Alice", "total": 12, "items": [{"sku": "A-1"}]},
}


@pytest.mark.parametrize(
    ("said", "works"),
    [
        ("{{event.id}}", True),
        ("from {{ event.payload['from'] }}", True),
        ("{{ event.payload.nick or 'nobody' }}", True),
        ("{{ event.payload.nick is None }}", True),
        ("{{ event.payload.total > 10 and 'many' or 'few' }}", True),
        ("{{ event.payload.items[0].sku + '!' }}", True),
        ("{{ round(event.payload.total / 7, 2) }}", True),
        ("{{ [len(event.payload.items), -event.payload.total] }}", True),
        ("{{\n  event.id\n}}", True),
        ("{{ '{' }}{name}}", True),
        ("{{ event.payload.items[0:1] }}", False),
        ("{{ [i.sku for i in event.payload.items] }}", False),
        ("{{ 'a' if event.id else 'b' }}", False),
        ("{{ event.payload.nick == null }}", False),
        ("{{ event.payload.get('name') }}", False),
        ("{{ event.payload.nick | default('nobody') }}", False),
        ("{{ event.payload.name ~ '!' }}", False),
        ("{{ event.payload.name. }}", False),
        ("{{{ event.id }}}", False),
        ("{{ payload.name }}", False),
        ("{{ now() }}", False),
    ],
)
async def test_a_template_that_never_gets_a_value_is_refused(b, said, works):
    """In a step it would go out as it is, and in the key it would fail every run."""
    assert (_render_template(said, {"event": EVENT}) != said) is works
    assert (render_concurrency_key(said, {"steps": {}, "event": EVENT}) is not None) is works
    for right, name in (
        ("prompt: Send it?", "prompt"),
        ("timeout_seconds: 900", "concurrency_key"),
    ):
        text = FLOW.replace(right, f"{name}: {json.dumps(said)}")
        if works:
            await save(b, text)
            continue
        with pytest.raises(ManifestError) as refused:
            await save(b, text)
        [fault] = refused.value.detail
        assert "cannot work out" in fault["msg"]


async def test_a_place_for_somebody_else_goes_out_as_it_is(b):
    """A letter with a place for a name: the engine does not know it, and leaves it."""
    letter = 'ref: "Dear {{name}}, {{ event.id }}"\n      to: [{as: "{{ name }}"}]'
    await save(b, SHIPPED.replace('ref: "{{ event.id }}"', letter))
    assert await run(b) == "Dear {{name}}, evt"


async def test_no_event_is_lost_with_the_key_that_a_refusal_names(b, vt):
    """One at a time for each sender. With the short form every run would fail, and
    after three of them the events would no longer be tried."""
    keyed = 'concurrency_key: "{{ event.payload.from }}"\n' + SHIPPED
    with pytest.raises(ManifestError) as refused:
        await save(b, keyed)
    form = re.search(r"write (\{\{ .*? \}\})", refused.value.detail[0]["msg"])
    assert form
    await save(b, keyed.replace("{{ event.payload.from }}", form[1]))
    for n in range(6):
        await arrives(b, n, {"from": ("Alice", "Bob")[n % 2]})
    await vt.run_until()
    assert sorted(b.handled()) == [f"evt-{n}" for n in range(6)]


@pytest.mark.parametrize("guide", ["docs/AGENT_BUILDER.md", "templates/AGENT_BUILDER.md"])
async def test_an_edit_takes_the_workflows_the_guide_shows(guide):
    text = (Path(__file__).parents[3] / guide).read_text(encoding="utf-8")
    shown = re.findall(r"```yaml\n(.*?)```", text, re.DOTALL)
    workflows = [example for example in shown if "\nsteps:" in f"\n{example}"]
    assert workflows
    for example in workflows:
        whole = example if "id" in yaml.safe_load(example) else f"id: example\n{example}"
        texts.parse(yaml.safe_load(whole)["id"], whole)
        assert workflow_faults.check(whole) == ([], [])
    for steps in (example for example in shown if example.startswith("  - id:")):
        faults, _ = workflow_faults.check(f"id: example\nsteps:\n{steps}")
        assert not [why for _, why in faults if "cannot work out" in why]


async def test_every_place_that_named_a_renamed_step_is_named(b):
    text = FLOW.replace("- id: tell", "- id: say")
    with pytest.raises(ManifestError) as refused:
        await save(b, text)
    lines = [_line_of("goto: tell"), _line_of("on_reject: tell")]
    assert [said["line"] for said in refused.value.detail] == lines


async def test_a_line_that_comes_from_an_anchor_is_named_by_its_step(b):
    again = "  - <<: *claim\n    id: again\n"
    await save(b, SHIPPED.replace("- id: claim", "- &claim\n    id: claim") + again)
    text = SHIPPED.replace("- id: claim", "- &claim\n    on_failure: stop\n    id: claim")
    with pytest.raises(ManifestError) as refused:
        await save(b, text + again)
    said = refused.value.detail
    assert [(r["line"], "abort or skip" in r["msg"]) for r in said] == [(10, True), (16, True)]


async def test_a_setting_in_place_of_an_anchor_s_is_not_there_twice(b):
    args = "&args {<<: &ref {ref: 'new {{ event.id }}', by: Alice}, by: Bob}"
    text = SHIPPED.replace('tool_args:\n      ref: "{{ event.id }}"', f"tool_args: {args}")
    await save(
        b, text + "  - {id: again, type: tool, tool_name: x, tool_args: {<<: *args, by: 1}}\n"
    )
    assert await run(b) == "new evt"
    [problem] = [said for said in (await read(b))["problems"] if said.startswith("Line")] or [""]
    assert problem == ""


@pytest.mark.parametrize(("steps", "line"), [("", 1), ("steps: []\n", 8)])
async def test_a_text_without_a_step_is_refused(b, steps, line):
    """Each event would count as done, with nothing done for it."""
    with pytest.raises(ManifestError) as refused:
        await save(b, SHIPPED[: SHIPPED.index("steps:")] + steps)
    [said] = refused.value.detail
    assert (said["line"], "has no steps" in said["msg"]) == (line, True)


async def test_a_setting_that_says_what_is_so_anyway_is_taken(b):
    """An agent's hook has it. A workflow always has the event's payload."""
    await save(b, says("new").replace("    requeue", "    include_payload: true\n    requeue"))
    assert await run(b) == "new evt"


@pytest.mark.parametrize("wrong", ["when", "if", "condition"])
async def test_the_form_a_refusal_names_for_a_step_with_a_condition_works(b, vt, wrong):
    """For whoever writes it the short way: the second try is right."""
    short = SHIPPED.replace(
        "    type: tool\n", f"    {wrong}: event.payload.urgent\n    type: tool\n"
    )
    with pytest.raises(ManifestError) as refused:
        await save(b, short)
    [said] = refused.value.detail
    before, last = re.findall(r"\{id: .*?\}(?= as | and |$)", said["msg"])
    await save(b, SHIPPED.replace("steps:\n", f"steps:\n  - {before}\n") + f"  - {last}\n")
    for n, payload in enumerate([{"urgent": True}, {"urgent": False}, {}]):
        await arrives(b, n, payload)
    await vt.run_until()
    assert b.handled() == ["evt-0"]


async def test_the_form_names_the_steps_there_are(b):
    with pytest.raises(ManifestError) as refused:
        await save(b, FLOW.replace("retry_count: 1", "when: value == 'gift'"))
    [said] = refused.value.detail
    assert "goto: claim}, {otherwise: true, goto: tell}]}" in said["msg"]


#: Conditions that say the other case in another way than with an ``otherwise``, and the
#: step that handles an event of the kind ``gift`` and one of another kind.
OTHER_WAYS = {
    "it goes on with the next one": (
        "branches: [{when: value == 'gift', goto: second}]",
        ("second", "first"),
    ),
    "the step says where it goes on": (
        "next: second\n    branches: [{when: value == 'gift', goto: first}]",
        ("first", "second"),
    ),
    "a branch that just goes on": (
        "branches: [{when: value == 'gift'}, {otherwise: true, goto: second}]",
        ("first", "second"),
    ),
    "an otherwise that is a no": (
        "branches: [{when: value == 'gift', otherwise: false, goto: second}]",
        ("second", "first"),
    ),
    "one case for all": ("branches: [{otherwise: true, goto: first}]", ("first", "first")),
    "both cases to the next one, and it says so": (
        "branches: [{when: value == 'gift', goto: first}, {otherwise: true, goto: first}]",
        ("first", "first"),
    ),
}


@pytest.mark.parametrize(("look", "handled"), OTHER_WAYS.values(), ids=OTHER_WAYS)
async def test_a_condition_may_say_the_other_case_in_another_way(b, look, handled):
    def step(name: str) -> str:
        args = f'{{ref: "{name} {{{{ event.id }}}}"}}'
        return f"  - {{id: {name}, type: tool, tool_name: create_task, tool_args: {args}, next: end}}\n"

    start = SHIPPED[: SHIPPED.index("  - id: claim")]
    look = f"  - id: look\n    type: condition\n    input: '{{{{ event.kind }}}}'\n    {look}\n"
    await save(b, start + look + step("first") + step("second") + "  - {id: end, type: noop}\n")
    for kind, by in zip(("gift", "sample"), handled, strict=True):
        event = {"id": "evt", "kind": kind}
        await b.engine.execute(WF, trigger_type="cron", initial_context={"event": event})
        assert b.handled()[-1] == f"{by} evt"


#: One step of the shipped text, written in other ways that run just as well.
TOOL = SHIPPED[SHIPPED.index("  - id: claim") :]
AS_GOOD = {
    "in one line": (
        "  - {id: claim, type: tool, tool_name: create_task, tool_args: {ref: '{{ event.id }}'}}\n"
    ),
    "with names in quotes": TOOL.replace("tool_args", '"tool_args"').replace("ref", "'ref'"),
    "with a comment": TOOL.replace("    type", "    # {{ later }}\n    type"),
    "with an argument that is called like a setting": (
        TOOL + "      when: soon\n      from: Bob\n      next: 1\n      yes: no\n      none:\n"
    ),
    "with an example of an answer": (
        TOOL + '      form: |\n        {"to": {"name": "x"}} or {name}, and {{name}}\n'
    ),
    "with an argument that has itself in it": TOOL + "      to: &to {name: Bob, cc: *to}\n",
    "with a block for somebody else": TOOL + "      form: \"{{ '{% if name %}' }}\"\n",
    "after a text that names the field it shows": (
        "  - {id: note, type: transform, expression: 'event.id: {{ event.id }}'}\n" + TOOL
    ),
    "after a condition that only leads on": (
        "  - {id: look, type: condition, branches: [{otherwise: true, goto: claim}]}\n" + TOOL
    ),
    "after a step that comes later in the text": (
        "  - {id: first, type: noop, next: last}\n"
        + TOOL.replace("}}", "}}{{ steps.last.tool_output }}")
        + "    next: end\n"
        + "  - {id: last, type: noop, next: claim}\n  - {id: end, type: noop}\n"
    ),
}


@pytest.mark.parametrize("step", AS_GOOD.values(), ids=AS_GOOD)
async def test_a_text_that_runs_as_it_says_is_taken(instance, step):
    text = SHIPPED.replace(TOOL, step)
    assert await run(instance(text)) == "evt", "a shipped file is not checked"
    b = instance()
    await save(b, text)
    assert await run(b) == "evt"
    assert not [said for said in (await read(b))["problems"] if said.startswith("Line")]


@pytest.mark.parametrize(
    "command",
    [
        'git log --pretty=format:\'{%n "commit": "%H"%n}\'',
        "curl 'https://example.com/items?filter={%22kind%22:%22gift%22}'",
        "docker ps --format '{{.Names}} {{ .Status }}'",
        "docker inspect web --format '{{range $k, $v := .Config.Labels}}{{$k}}={{$v}} {{end}}'",
        "gh run list --json event --template '{{- range . -}} {{.event}} {{- end -}}'",
    ],
)
async def test_a_command_with_braces_of_its_own_is_taken(b, command):
    assert _render_template(command, {"event": {"payload": {}}, "steps": {}}) == command
    await save(b, SHIPPED.replace(TOOL, TOOL + f"      command: {json.dumps(command)}\n"))
    assert await run(b) == "evt"
    assert not [said for said in (await read(b))["problems"] if said.startswith("Line")]


async def test_what_is_too_deep_to_read_is_refused_like_the_rest(b):
    deep = "-" * 100_000 + "int(value)"
    for right, wrong in (("value == 'gift'", deep), ("Send it?", f'"{{{{ {deep} }}}}"')):
        with pytest.raises(ManifestError) as refused:
            await save(b, FLOW.replace(right, wrong))
        [said] = refused.value.detail
        assert said["line"] == _line_of(right)
        assert len(said["msg"]) < 1000


#: The ways through a few steps, and which of them come back to where the run was.
WAYS = {
    "a step that goes to itself": (
        [
            "{id: check, type: condition, input: x, branches: [{otherwise: true, goto: check}]}",
        ],
        ["Line 9: the step 'check' goes back to 'check'"],
    ),
    "one that does so until a condition changes": (
        [
            "{id: check, type: condition, input: x, branches: [{when: value == 'y', goto: end}, "
            "{otherwise: true, goto: check}]}",
            "{id: end, type: noop}",
        ],
        ["Line 9: the step 'check' goes back to 'check'"],
    ),
    "a circle of several steps": (
        ["{id: one, type: noop, next: two}", "{id: two, type: noop, next: one}"],
        ["Line 10: the step 'two' goes back to 'one'"],
    ),
    "a circle that is closed by the order of the steps": (
        [
            "{id: one, type: noop}",
            "{id: two, type: condition, input: x, branches: [{when: value == 'y', goto: end}]}",
            "{id: three, type: noop, next: one}",
            "{id: end, type: noop}",
        ],
        ["Line 11: the step 'three' goes back to 'one'"],
    ),
    "a no after which it asks again": (
        [
            "{id: write, type: noop}",
            "{id: ask, type: approval, prompt: 'Send it?', on_reject: write}",
            "{id: send, type: noop}",
        ],
        ["Line 10: the step 'ask' goes back to 'write'"],
    ),
    "a way back that then goes on": (
        [
            "{id: look, type: condition, input: x, branches: [{when: value == 'y', goto: held}]}",
            "{id: close, type: noop, next: done}",
            "{id: held, type: noop, next: close}",
            "{id: done, type: noop}",
        ],
        [],
    ),
    "a way over other steps": (
        ["{id: one, type: noop, next: end}", "{id: two, type: noop}", "{id: end, type: noop}"],
        [],
    ),
}


@pytest.mark.parametrize(("steps", "said"), WAYS.values(), ids=WAYS)
async def test_steps_that_go_round_in_a_circle_are_saved_and_named(instance, steps, said):
    """Some of them end, so none is refused: whoever saves it is told."""
    text = SHIPPED[:FIRST_STEP] + "".join(f"  - {step}\n" for step in steps)
    b = instance(text)
    shipped = (await read(b))["problems"]
    assert [problem.split(".")[0] for problem in shipped] == said
    assert all("repeats at once" in problem for problem in shipped)
    await save(b, text + "# edited\n")
    now = await read(b)
    assert (now["edited"], now["problems"]) == (True, shipped)


HOOK = SHIPPED[SHIPPED.index("  - type: hook") : SHIPPED.index("steps:")]


async def test_a_list_in_a_match_is_saved_and_named(b, vt):
    """It asks for all of these, which is right for a field that is a list. For one of
    these, what it says to write works."""

    async def saved(*matches: str) -> list[str]:
        hooks = "".join(f"{HOOK}    match: {match}\n" for match in matches)
        await save(b, SHIPPED.replace(HOOK, hooks))
        return [said for said in (await read(b))["problems"] if said.startswith("Line")]

    async def handled(first: int) -> list[str]:
        for n, kind in enumerate(["gift", "sample", "other", ["sample", "gift"]], first):
            await arrives(b, n, {"kind": kind})
        await vt.run_until()
        return [name for name in b.handled() if int(name.removeprefix("evt-")) >= first]

    [said] = await saved("{kind: [gift, sample]}")
    assert said.startswith("Line 8: ")
    assert "'kind'" in said
    assert "one trigger for each" in said
    assert await handled(0) == ["evt-3"]
    assert await saved("{kind: gift}", "{kind: sample}") == []
    assert await handled(10) == ["evt-10", "evt-11", "evt-13"]
    assert await saved("{kind: [gift]}") == [], "a shipped file has a list of one"


async def test_a_delivery_of_the_workflow_is_saved_and_named(b):
    """A shipped file has one, and no run looks at it."""
    await save(b, says("new") + "delivery: {mode: announce, channel: telegram, to: Alice}\n")
    with patch("robothor.engine.delivery.deliver") as deliver:
        assert await run(b) == "new evt"
    deliver.assert_not_called()
    [said] = [said for said in (await read(b))["problems"] if said.startswith("Line")]
    assert said.startswith("Line 14: ")
    assert "one of its steps" in said


@pytest.mark.parametrize("name", ["gather.mail", "gather-mail"])
async def test_a_step_whose_id_is_no_name_is_written_in_brackets(b, name):
    """The step ``gather`` is there as well, so the short form would be empty."""
    look = (
        f"  - {{id: gather, type: noop}}\n  - {{id: {name}, type: transform, expression: mail}}\n"
    )
    text = SHIPPED.replace("steps:\n", f"steps:\n{look}")
    with pytest.raises(ManifestError) as refused:
        await save(b, says(f"{{{{ steps.{name}.output_text }}}}", text))
    [said] = refused.value.detail
    right = f"{{{{ steps['{name}'].output_text }}}}"
    assert f"write {right}" in said["msg"]
    await save(b, says(right, text))
    assert await run(b) == "mail evt"


async def test_a_shipped_text_with_such_a_fault_comes_back_as_the_shipped_one_only(instance):
    b = instance(FLOW.replace("goto: ask", "goto: aks"))
    await save(b, FLOW)
    faulty = (await history(b))[-1]
    await b.engine.texts.restore(WF, faulty["stamp"], ALICE)
    assert (await read(b))["edited"] is False, "it runs as it did before anybody edited it"
    await save(b, FLOW)
    b.data = SHIPPED
    await b.restart()
    with pytest.raises(ManifestError) as refused:
        await b.engine.texts.restore(WF, faulty["stamp"], ALICE)
    assert "'aks'" in refused.value.detail[0]["msg"]
    assert (await read(b))["text"] == FLOW


async def test_after_a_refusal_the_last_good_edit_runs(b):
    await save(b, says("new"))
    with pytest.raises(ManifestError):
        await save(b, says("newer").replace("steps:", "steps"))
    assert await run(b) == "new evt"
    await b.restart()
    assert await run(b) == "new evt"


@pytest.mark.parametrize("kind", ["platform.order.paid", "platform.Order Paid"])
async def test_another_event_of_a_stream_the_engine_reads_is_heard_at_once(b, vt, kind):
    """The type of a webhook's event is the sender's own word, also with a blank in it."""
    await save(b, SHIPPED.replace("platform.order.created", kind))
    await b.publish(1)  # an order that was created
    paid = {b"type": kind.encode(), b"id": b"evt-paid", b"payload": b"{}"}
    await b.hooks._dispatch(STREAM, b"9-0", paid, b.redis, GROUP)
    await vt.run_until()
    assert b.handled() == ["evt-paid"]


async def test_the_streams_of_the_text_in_force_need_no_consumer(b):
    """Redis is away, so the engine reads no stream: an edit of a step is still saved."""
    b.engine.texts.streams = frozenset()
    await save(b, says("new"))
    assert await run(b) == "new evt"


@pytest.mark.parametrize(
    ("workflow_id", "status"),
    [("another-flow", 404), ("../order-flow", 422), ("", 422), (".history", 422), ("a/b", 422)],
)
async def test_an_unknown_workflow(b, workflow_id, status):
    stamp = "20260101T000000.000000Z"
    for asked in (
        b.engine.texts.save(workflow_id, says("new"), ALICE),
        b.engine.texts.use_shipped(workflow_id, ALICE),
        b.engine.texts.restore(workflow_id, stamp, ALICE),
        b.engine.texts.document(workflow_id),
        b.engine.texts.history(workflow_id),
        b.engine.texts.version(workflow_id, stamp),
    ):
        with pytest.raises(ManifestError) as refused:
            await asked
        assert refused.value.status_code == status


async def test_a_shipped_workflow_whose_id_is_a_path_is_not_written(instance, engine_config):
    b = instance(SHIPPED.replace("id: order-flow", "id: ../../outside"))
    with pytest.raises(ManifestError) as refused:
        await b.engine.texts.save(
            "../../outside", says("new").replace("order-flow", "../../outside"), ALICE
        )
    assert refused.value.status_code == 422
    assert not list(engine_config.workspace.parent.rglob("outside.yaml"))
    assert not (engine_config.workspace / "brain").exists()


async def test_a_directory_that_is_a_link_is_not_written_through(b, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    (b.config.workspace / "brain").mkdir()
    (b.config.workspace / "brain" / "workflows").symlink_to(elsewhere)
    await b.restart()
    with pytest.raises(ManifestError) as refused:
        await save(b, says("new"))
    assert refused.value.status_code == 422
    assert "symbolic link" in refused.value.detail
    assert (await read(b))["locked"] == refused.value.detail
    assert list(elsewhere.iterdir()) == []
    assert await run(b) == "evt"


async def test_nothing_is_saved_where_the_history_is_a_link(b, tmp_path_factory):
    """A save that could not be undone is refused; the edit there is stays in force."""
    await save(b, says("new"))
    kept = b.config.workspace / "brain" / "workflows" / ".history"
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    kept.rename(elsewhere / "history")
    kept.symlink_to(elsewhere / "history")
    await b.restart()
    before = sorted(elsewhere.rglob("*"))
    with pytest.raises(ManifestError) as refused:
        await save(b, says("newer"))
    assert refused.value.status_code == 422
    assert "symbolic link" in refused.value.detail
    assert sorted(elsewhere.rglob("*")) == before
    assert await run(b) == "new evt"
    [row] = await history(b)
    assert (row["stamp"], row["in_force"]) == ("", True)


async def test_a_full_disk_leaves_the_text_in_force(b):
    await save(b, says("new"))
    full = patch("robothor.engine.manifest_store.write_atomically", side_effect=OSError(28, "x"))
    with full, pytest.raises(ManifestError) as refused:
        await save(b, says("newer"))
    assert refused.value.status_code == 422
    assert "not writable" in refused.value.detail
    assert await run(b) == "new evt"
    assert [row["actor"] for row in await history(b)] == [ALICE, ""]


# ─── Two people at once ──────────────────────────────────────────────


async def test_of_two_saves_from_the_same_read_one_is_kept(b):
    opened = (await read(b))["read_stamp"]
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
    opened = (await read(b))["read_stamp"]
    await save(b, says("new"), written_from=opened)
    first = (await history(b))[-1]["stamp"]
    for late in (
        b.engine.texts.restore(WF, first, BOB, written_from=opened),
        b.engine.texts.use_shipped(WF, BOB, written_from=opened),
    ):
        with pytest.raises(ManifestError) as refused:
            await late
        assert refused.value.status_code == 409
    assert await run(b) == "new evt"


async def test_a_request_that_ends_early_leaves_file_and_engine_the_same(b, vt):
    async def thread(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        result = fn(*args, **kwargs)
        await asyncio.sleep(0)  # and the loop goes on meanwhile, as with a real one
        return result

    with patch("asyncio.to_thread", new=thread):  # ends before the clock's own patch does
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
    rows = await history(b)
    assert [(row["actor"], row["reason"], row["shipped"], row["in_force"]) for row in rows] == [
        (BOB, "", False, True),
        (ALICE, "say one", False, False),
        ("", "", True, False),
    ]
    assert [row["chars"] for row in rows] == [len(says("two")), len(says("one")), len(SHIPPED)]
    assert all(row["at"] and row["stamp"] for row in rows)
    assert await text_of(b, rows[-1]) == SHIPPED
    assert set(rows[0]) == {"stamp", "actor", "at", "reason", "chars", "shipped", "in_force"}
    assert set(await b.engine.texts.version(WF, rows[0]["stamp"])) == {
        *("stamp", "actor", "at", "reason", "shipped", "text")
    }


async def test_a_restored_version_runs_next_and_is_a_version_itself(b):
    await save(b, says("one"), ALICE)
    await save(b, says("two"), ALICE)
    one = (await history(b))[1]
    await b.engine.texts.restore(WF, one["stamp"], BOB)
    assert await run(b) == "one evt"
    newest, *before = await history(b)
    assert len(before) == 3
    assert (newest["actor"], newest["in_force"]) == (BOB, True)
    assert newest["reason"] == "Restored an earlier version"


async def test_the_first_edit_can_be_undone_from_the_history(b):
    await save(b, says("new"))
    await b.engine.texts.restore(WF, (await history(b))[-1]["stamp"], ALICE)
    assert await run(b) == "evt"
    assert (await read(b))["edited"] is False, "it is the shipped text again"


async def test_using_the_shipped_version_takes_the_edit_away(b):
    await save(b, says("new"))
    await b.engine.texts.use_shipped(WF, BOB)
    assert await run(b) == "evt"
    assert not edited_file(b).exists()
    newest = (await history(b))[0]
    assert (newest["actor"], newest["shipped"], newest["in_force"]) == (BOB, True, True)

    b.data = says("newer shipped")
    await b.restart()
    assert await run(b) == "newer shipped evt", "and updates reach it again"


async def test_using_the_shipped_version_when_it_is_in_use_changes_nothing(b):
    await b.engine.texts.use_shipped(WF, ALICE)
    assert await history(b) == []


async def test_what_an_update_shipped_is_kept_before_the_next_edit(b):
    await save(b, says("one"))
    await b.engine.texts.use_shipped(WF, ALICE)
    b.data = says("newer shipped")
    await b.restart()
    in_force = (await history(b))[0]
    assert (in_force["stamp"], in_force["actor"], in_force["shipped"]) == ("", "", True)
    assert in_force["in_force"] is True
    await save(b, says("two"))
    rows = await history(b)
    assert [row["shipped"] for row in rows] == [False, True, True, False, True]
    assert await text_of(b, rows[1]) == says("newer shipped")


async def test_a_text_changed_on_the_disk_is_kept_before_it_is_replaced(b):
    await save(b, says("one"))
    edited_file(b).write_text(says("by hand"))
    await save(b, says("two"), BOB)
    rows = await history(b)
    assert [row["actor"] for row in rows] == [BOB, "", ALICE, ""]
    assert await text_of(b, rows[1]) == says("by hand")


async def test_fifty_versions_are_kept(b):
    for n in range(55):
        await save(b, says(str(n)))
    rows = await history(b)
    assert len(rows) == 50
    assert await text_of(b, rows[-1]) == says("5")
    folder = b.config.workspace / "brain" / "workflows" / ".history" / WF
    assert len(list(folder.iterdir())) == 50


@pytest.mark.parametrize("stamp", ["../order-flow", "", "20260101T000000.000000Z/../x", "latest"])
async def test_a_version_that_is_no_stamp(b, stamp):
    await save(b, says("new"))
    for asked in (b.engine.texts.version(WF, stamp), b.engine.texts.restore(WF, stamp, ALICE)):
        with pytest.raises(ManifestError) as refused:
            await asked
        assert refused.value.status_code == 422


async def test_a_version_that_is_not_there(b):
    with pytest.raises(ManifestError) as refused:
        await b.engine.texts.restore(WF, "20260101T000000.000000Z", ALICE)
    assert refused.value.status_code == 404


async def test_an_earlier_version_the_engine_can_no_longer_use_is_not_restored(b):
    """Its stream was read when it was saved; the agent that needed it is gone since."""
    b.engine.texts.streams = frozenset({"platform", "billing"})
    await save(b, SHIPPED.replace("stream: platform", "stream: billing"))
    await save(b, says("new"))
    b.engine.texts.streams = frozenset({"platform"})
    billing = (await history(b))[1]
    with pytest.raises(ManifestError) as refused:
        await b.engine.texts.restore(WF, billing["stamp"], ALICE)
    [said] = refused.value.detail
    assert "'billing'" in said["msg"]
    assert await run(b) == "new evt"


# ─── What the page and the main agent read ───────────────────────────


async def test_it_reads_the_text_in_force_who_saved_it_and_the_shipped_one(b):
    before = await read(b)
    assert before == {
        "workflow_id": WF,
        "text": SHIPPED,
        "read_stamp": before["read_stamp"],
        "edited": False,
        "last_change": None,
        "shipped_text": SHIPPED,
        "newer_shipped": False,
        "problems": before["problems"],
        "error": None,
        "locked": "",
    }
    await save(b, says("new"), reason="say new", written_from=before["read_stamp"])
    now = await read(b)
    assert (now["text"], now["edited"], now["shipped_text"]) == (says("new"), True, SHIPPED)
    assert now["last_change"] == (await history(b))[0]
    assert (now["last_change"]["actor"], now["last_change"]["reason"]) == (ALICE, "say new")
    assert now["newer_shipped"] is False
    assert now["read_stamp"] != before["read_stamp"]


async def test_a_newer_shipped_version_is_named_beside_the_edit(b):
    await save(b, says("new"))
    b.data = says("newer shipped")
    await b.restart()
    now = await read(b)
    assert now["newer_shipped"] is True
    assert (now["text"], now["shipped_text"]) == (says("new"), says("newer shipped"))
    await save(b, says("both"), BOB)
    assert (await read(b))["newer_shipped"] is False, "saved with that one in sight"
    await b.restart()
    assert (await read(b))["newer_shipped"] is False


async def test_going_back_to_before_an_update_does_not_hide_the_update(b):
    await save(b, says("one"))
    b.data = says("newer shipped")
    await b.restart()
    await save(b, says("two"))
    two, one, shipped_then = await history(b)
    for version, runs, newer in (
        (one, "one evt", True),
        (two, "two evt", False),
        (shipped_then, "evt", True),
    ):
        await b.engine.texts.restore(WF, version["stamp"], ALICE)
        assert await run(b) == runs
        assert (await read(b))["newer_shipped"] is newer
        await b.restart()
        assert (await read(b))["newer_shipped"] is newer
    await b.engine.texts.use_shipped(WF, ALICE)
    assert await run(b) == "newer shipped evt"
    assert (await read(b))["newer_shipped"] is False


async def test_an_edit_changed_on_the_disk_has_no_known_author(b):
    await save(b, says("new"))
    edited_file(b).write_text(says("by hand"))
    await b.restart()
    now = await read(b)
    assert (now["text"], now["edited"]) == (says("by hand"), True)
    assert (now["last_change"]["actor"], now["last_change"]["stamp"]) == ("", "")
    assert now["last_change"]["at"]


async def test_a_tool_an_update_removed_is_named_and_the_edit_stays(b):
    tools = b.engine.runner.registry.registered_tool_names
    tools.return_value = {"create_task"}
    await save(b, says("new"))
    assert (await read(b))["problems"] == []
    await b.restart()
    b.engine.runner.registry.registered_tool_names.return_value = {"another_tool"}
    now = await read(b)
    assert now["text"] == says("new")
    [problem] = now["problems"]
    assert "'claim'" in problem
    assert "'create_task'" in problem


async def test_an_agent_that_does_not_exist_is_named(b):
    parallel = "  - id: ask\n    type: parallel\n    parallel_steps:\n"
    parallel += "      - {id: one, type: agent, agent_id: example-agent, message: go}\n"
    await save(b, SHIPPED + parallel)
    [problem] = [p for p in (await read(b))["problems"] if "agent" in p]
    assert "'one'" in problem
    assert "'example-agent'" in problem


@pytest.mark.parametrize(
    ("manifest", "why"),
    [("", "does not exist"), (BROKEN_AGENT, "does not load"), ("id: [", "does not load")],
    ids=["missing", "broken", "no yaml"],
)
async def test_the_start_says_which_agent_a_step_cannot_use(
    instance, engine_config, caplog, manifest, why
):
    if manifest:
        (engine_config.manifest_dir / "example-agent.yaml").write_text(manifest)
    ask = "  - {id: ask, type: agent, agent_id: example-agent, message: go}\n"
    b = instance(SHIPPED + ask)
    logged = [r.getMessage() for r in caplog.records]
    [warning] = [said for said in logged if said.startswith("Config validation [workflow:")]
    [problem] = [p for p in (await read(b))["problems"] if "agent" in p]
    for said in (warning, problem):
        assert "'ask'" in said
        assert "'example-agent'" in said
        assert why in said


async def test_a_schedule_set_on_the_page_is_named_when_the_text_has_another(instance):
    b = instance(SCHEDULED)
    await b.engine.edits.set_schedule(WF, "30 14 * * *", "UTC", ALICE)
    [problem] = [p for p in (await read(b))["problems"] if "schedule" in p]
    assert "30 14 * * *" in problem
