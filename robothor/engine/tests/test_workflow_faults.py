"""An edit may say what the engine reads, and nothing else.

The settings that a save takes (``workflow_faults``) are held here against what
``parse_workflow`` asks a text for, and against what a run of each type of step looks
at. Nothing beside those two reads a workflow's settings. The check has to read a text
as the engine does, whatever is in it. What a save refuses, and with which words:
``test_workflow_texts.py``.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import AsyncMock, patch

import pytest
import yaml

from robothor.engine import workflow_faults
from robothor.engine.approvals import ApprovalDecision
from robothor.engine.manifest_store import ManifestError
from robothor.engine.models import AgentConfig, WorkflowStepDef, WorkflowStepType
from robothor.engine.tests import test_workflow_texts as bench
from robothor.engine.tests.test_workflow_pause import WF
from robothor.engine.tests.test_workflow_texts import save
from robothor.engine.workflow import parse_workflow

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.asyncio

vt, instance, b = bench.vt, bench.instance, bench.b  # its fixtures

#: One step of each type, with every setting that a run of it looks at.
STEPS = {
    "agent": "agent_id: example-agent, message: go",
    "tool": "tool_name: create_task, tool_args: {ref: x}, tool_timeout_seconds: 5",
    "condition": "input: x, branches: [{when: value == 'x', nobody: 1}, {otherwise: true, goto: done}]",
    "transform": "expression: x",
    "parallel": "max_concurrent: 1, parallel_steps: [{id: inner, type: noop}]",
    "approval": "prompt: ok, approval_timeout_hours: 1, on_timeout: reject, on_reject: done",
    "llm": "prompt: x, system_prompt: y, model: fast, output_schema: {type: object}, "
    "temperature: 1, max_tokens: 9",
    "classify": "prompt: x, system_prompt: y, model: fast, categories: [a], temperature: 1, "
    "max_tokens: 9",
    "noop": "",
}
#: What a step has, whatever its type.
ANY = {"id", "type", "next", "on_failure", "retry_count"}
#: Settings that have another name once they are parsed.
FIELDS = {"input_expr": "input", "transform_expr": "expression"}


def text_of(*types: str) -> str:
    """A text with a step of each of these types; every entry has a setting too many."""
    steps = "".join(f"  - {{id: {t}, type: {t}, nobody: 1, {STEPS[t]}}}\n" for t in types)
    return f"""\
id: {WF}
nobody: 1
triggers:
  - {{type: cron, cron: "0 6 * * *", nobody: 1}}
  - {{type: hook, stream: platform, event_type: platform.order.created, nobody: 1}}
  - {{type: manual, nobody: 1}}
steps:
{steps}  - {{id: done, type: noop}}
"""


async def taken(b: Any) -> dict[str, set[str]]:
    """The settings that the refusals name, by what has them."""
    with pytest.raises(ManifestError) as refused:
        await save(b, text_of(*STEPS))
    said = [str(r["msg"]) for r in refused.value.detail]
    found = [re.fullmatch(r"line \d+: (.*) has no setting 'nobody', only (.*)", s) for s in said]
    assert all(found), said
    return {match[1]: set(match[2].split(", ")) for match in found if match}


class Asked(dict[str, Any]):
    """An entry of a text that notes which settings it is asked for."""

    def __init__(self, entry: dict[str, Any], names: set[str]) -> None:
        super().__init__(entry)
        self.names = names

    def __getitem__(self, name: str) -> Any:
        self.names.add(name)
        return super().__getitem__(name)

    def __contains__(self, name: object) -> bool:
        self.names.add(str(name))
        return super().__contains__(name)

    def get(self, name: str, default: Any = None) -> Any:
        self.names.add(name)
        return super().get(name, default)


async def test_a_save_takes_what_the_parser_asks_for_and_nothing_else(b):
    data = yaml.safe_load(text_of(*STEPS))
    asked: dict[str, set[str]] = {
        "workflow": set(),
        "trigger": set(),
        "step": set(),
        "branch": set(),
    }
    for step in data["steps"]:
        for name, kind in (("branches", "branch"), ("parallel_steps", "step")):
            if name in step:
                step[name] = [Asked(entry, asked[kind]) for entry in step[name]]
    for name, kind in (("triggers", "trigger"), ("steps", "step")):
        data[name] = [Asked(entry, asked[kind]) for entry in data[name]]
    parse_workflow(Asked(data, asked["workflow"]))

    names = await taken(b)

    # No run looks at ``delivery``, so a refusal does not offer it.
    assert names.pop("a workflow") == asked["workflow"] - {"delivery"}
    assert names.pop("a branch") == asked["branch"]
    triggers = {what: names.pop(what) for what in list(names) if "trigger" in what}
    assert set(triggers) == {f"a trigger of type {t}" for t in ("cron", "hook", "manual")}
    assert set().union(*triggers.values()) == asked["trigger"]
    assert set(names) == {f"a step of type {t}" for t in WorkflowStepType}
    assert set().union(*names.values()) == asked["step"]


class Read(WorkflowStepDef):
    """A step that notes which of its settings a run looks at."""

    names: ClassVar[set[str]] = set()

    def __getattribute__(self, name: str) -> Any:
        if not name.startswith("_"):
            Read.names.add(FIELDS.get(name, name))
        return super().__getattribute__(name)


@pytest.mark.parametrize("kind", STEPS)
async def test_a_step_takes_what_a_run_of_its_type_looks_at(b, kind):
    wf = parse_workflow(yaml.safe_load(text_of(kind)))
    b.engine._workflows[WF] = wf
    step, answer = wf.steps[0], '{"category": "a"}'
    agent = SimpleNamespace(
        id="run", output_text=answer, status=SimpleNamespace(value="completed"), error_message=None
    )
    b.engine.runner.execute = AsyncMock(return_value=agent)
    message = SimpleNamespace(message=SimpleNamespace(content=answer))
    model = AsyncMock(return_value=SimpleNamespace(choices=[message]))
    unanswered = SimpleNamespace(
        is_pending=False, status=ApprovalDecision.EXPIRED, decided_by=None, decision_note=""
    )
    config = AgentConfig(id="example-agent", name="Example")
    llm = "robothor.engine.workflow_llm"
    with (
        patch("robothor.engine.config.load_agent_config_or_reason", return_value=(config, "")),
        patch("robothor.engine.delivery.deliver", AsyncMock()),
        patch("robothor.engine.approvals.get_approval", return_value=unanswered),
        patch(f"{llm}.pooled_acompletion", model),
        patch(f"{llm}.resolve_tier_model", side_effect=lambda tier, **kw: kw["explicit"]),
        patch(f"{llm}.chain_with_last_resort", side_effect=lambda model: [model]),
    ):
        step.__class__ = Read
        Read.names = set()
        run = await b.engine.execute(WF, trigger_type="manual")
        looked_at = set(Read.names)

    assert run.step_results[0].status == "completed", run.step_results[0].error_message
    if kind == "approval":
        # A settled gate reads its decision policy. A newly pending gate
        # additionally reads the declared deadline before checkpointing.
        with (
            patch("robothor.engine.approvals.get_approval", return_value=None),
            patch.object(
                b.engine, "_persist_step", return_value=SimpleNamespace(newly_created=False)
            ),
        ):
            await b.engine.execute(WF, trigger_type="manual")
        looked_at |= Read.names
    assert looked_at - ANY == set(yaml.safe_load(f"{{{STEPS[kind]}}}"))
    assert (await taken(b))[f"a step of type {kind}"] == (looked_at | ANY)


async def test_a_template_may_ask_for_what_a_run_keeps_of_a_step(b):
    b.engine._workflows[WF] = parse_workflow(yaml.safe_load(text_of("parallel")))
    run = await b.engine.execute(WF, trigger_type="manual")
    kept = list(run.context["steps"]["done"])
    assert kept == list(run.context["steps"]["inner"]), "the same inside a parallel step"

    with pytest.raises(ManifestError) as refused:
        await save(b, bench.says("{{ steps.claim.nobody }}"))
    [said] = refused.value.detail
    named = re.search(r"keeps of a step only (.*?);", said["msg"])
    assert named
    assert named[1].split(", ") == kept
    await save(b, bench.says("".join(f"{{{{ steps.claim.{name} }}}}" for name in kept)))


async def test_the_check_reads_a_text_as_the_engine_does():
    """With anchors, a setting in place of an anchor's, and one that is there twice."""
    text = f"""\
id: {WF}
since: 2026-01-01
base: &base {{type: tool, on_failure: skip, tool_args: &args {{ref: a, list: [1, 2.5, null]}}}}
more: &more {{retry_count: 1, on_failure: abort}}
steps:
  - {{id: one, <<: *base, on_failure: abort}}
  - {{id: two, <<: [*more, *base], tool_args: {{<<: *args, ref: b}}}}
  - {{id: three, type: noop, id: four, kinds: !!set {{a, b}}, raw: !!binary aGVsbG8=}}
"""
    assert workflow_faults._Reader(text).get_single_data() == yaml.safe_load(text)


#: What nobody expects in a setting. A file may have it all the same.
ODD = (None, True, 5, "", "x", "{{ x }}", [], ["x"], [{}], {}, {"x": 1})


def places(part: Any) -> Iterator[tuple[Any, Any]]:
    """Each setting and each entry in a text: what it is in, and its name or number."""
    for key, value in part.items() if isinstance(part, dict) else enumerate(part):
        yield part, key
        if isinstance(value, dict | list):
            yield from places(value)


async def test_the_faults_of_whatever_loads_can_be_named():
    """The page reads them beside the text, and has to open for each file that loads."""
    data, loads = yaml.safe_load(text_of(*STEPS)), 0
    for part, key in list(places(data)):
        right = part[key]
        for odd in ODD:
            part[key] = odd
            text = yaml.safe_dump(data)
            try:
                parse_workflow(yaml.safe_load(text))
            except Exception:  # noqa: S112 - it does not load
                continue
            workflow_faults.check(text)
            loads += 1
        part[key] = right
    assert loads > 500
