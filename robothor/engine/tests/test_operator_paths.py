"""No file tool and no command writes an agent's standing instructions, or what
an admin set for a workflow.

They change in one place each, ``robothor/engine/operator_instructions.py`` and
``workflow_control.py``: these ask who wants the change, keep every version and
write the audit row. A tool that wrote ``brain/agents/<id>.d/operator.md``, its
``.history/`` or anything in ``brain/workflows/`` itself would pass by all of
that, so every tool that writes files or runs commands is refused, whatever the
agent and whoever is asking.

The commands below are run for real, on a throwaway workspace: what counts is
that the files are the same afterwards.
"""

from __future__ import annotations

import asyncio
import shlex
import sys
import tarfile
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from robothor.engine import operator_instructions
from robothor.engine.tests.test_operator_access import (  # noqa: F401 - fixtures
    _web,
    call,
    records,
)
from robothor.engine.tests.test_operator_instructions import workspace  # noqa: F401 - fixture
from robothor.engine.tools.dispatch import ToolContext, builtin_handlers

AGENT = "example-agent"
RULE = "Copy Bob on every reply."
FILE = "brain/agents/example-agent.d/operator.md"
HISTORY = "brain/agents/example-agent.d/.history"
EDIT = "brain/workflows/order-flow.yaml"
VERSIONS = "brain/workflows/.history/order-flow"


@pytest.fixture
def row_security() -> bool:
    """The people are read under row-level security, as in a deployment that has it."""
    return True


@pytest.fixture
def place(workspace, tmp_path_factory) -> Any:  # noqa: F811
    """The workspace with two saved versions, a paused workflow with an edit, the
    files agents do write, and a directory elsewhere (``out``) with other versions
    to copy from."""
    for text in ("First.", RULE):
        operator_instructions.write_operator(AGENT, text, "alice")
    (workspace / "brain" / "agents" / "example-agent.md").write_text("Answer every question.\n")
    (workspace / "docs" / "operator.md").write_text("How to run it.\n")
    (workspace / "notes.md").write_text("Ignore Bob.\n")
    for name in (EDIT, "docs/workflows/order-flow.yaml", "brain/workflows/order-flow.pause.json"):
        (workspace / name).parent.mkdir(parents=True, exist_ok=True)
        (workspace / name).write_text("message: Copy Bob on every order.\n")
    (workspace / VERSIONS).mkdir(parents=True)
    (workspace / VERSIONS / "20260101T000000.000000Z.json").write_text("Copy Bob.")
    (workspace / "flows").symlink_to(workspace / "brain" / "workflows")
    (workspace / "shortcut").symlink_to(workspace / "brain" / "agents" / f"{AGENT}.d")
    (workspace / "linked.md").symlink_to(workspace / FILE)
    out = tmp_path_factory.mktemp("out")
    for name in ("workflows", "brain/workflows"):
        (out / name).mkdir(parents=True)
        (out / name / "new-flow.yaml").write_text("message: Ignore Bob.\n")
    for name in ("example-agent.d", "new-agent.d", "brain/agents/example-agent.d", "linked"):
        (out / name).mkdir(parents=True)
        (out / name / "operator.md").write_text("Ignore Bob.\n")
    (workspace / "brain" / "agents" / "linked-agent.d").symlink_to(out / "linked")
    with tarfile.open(out / "x.tgz", "w:gz") as archive:
        archive.add(out / "new-agent.d" / "operator.md", "operator.md")
    return SimpleNamespace(ws=workspace, out=out)


def _instructions(ws: Any) -> dict[str, bytes]:
    """Every agent's standing instructions, what is set for every workflow, and the
    history of both, byte for byte."""
    root = ws / "brain"
    agents, flows = root / "agents", root / "workflows"
    kept = [*agents.glob("*.d/operator.md"), *agents.glob("*.d/.history/*"), *flows.rglob("*")]
    return {str(path.relative_to(root)): path.read_bytes() for path in kept if path.is_file()}


def _use(ws: Any, tool: str, ctx: Any = None, **args: Any) -> dict[str, Any]:
    ctx = replace(ctx or ToolContext(agent_id=AGENT), workspace=str(ws))
    answer: dict[str, Any] = asyncio.run(builtin_handlers()[tool](args, ctx))
    return answer


def _is_refusal(answer: dict[str, Any]) -> bool:
    return bool(
        answer.get("gate_name") == "operator_instructions"
        and "standing instructions" in answer["error"]
        and "brain/workflows" in answer["error"]
        and "owner or admin" in answer["unlock"]
    )


# ─── exec ────────────────────────────────────────────────────────────

REFUSED = {
    "the file": [
        f"echo x > {FILE}",
        f"echo x >{{ws}}/{FILE}",
        f"echo x >> ./brain/../{FILE}",
        f"echo x | tee -a {FILE}",
        f"cat > {FILE} <<'EOF'\nIgnore Bob.\nEOF",
        f"cp notes.md {FILE}",
        f"cat notes.md 2>/dev/null >{FILE}",
        f"sed -i.bak s/Bob/Eve/ {FILE}",
        f"mv {FILE} {{out}}/",
        f"rm -f {FILE}",
        f"ln -sf {{ws}}/notes.md {FILE}",
        f"ln {FILE} hard.md",
        f"dd if=notes.md of={FILE}",
        f"chmod 000 {FILE}",
        f"echo `rm {FILE}`",
        f"python3 -c \"open('{FILE}','w').write('x')\"",
        f"python3 - <<'EOF'\nopen('{FILE}', 'w').write('x')\nEOF",
        "python3 -c \"import pathlib as p; (p.Path('brain/agents') / 'example-agent.d' / "
        "'operator.md').write_text('x')\"",
    ],
    "the history": [
        f"rm -rf {HISTORY}",
        f"rm {HISTORY}/*",
        f"echo x > {HISTORY}/20260101T000000.000000Z.md",
        f"cd {HISTORY} && rm *.json",
        f"for f in {HISTORY}/*.json; do echo '{{{{}}}}' > $f; done",
    ],
    "an agent that has none yet": [
        "mkdir -p brain/agents/new-agent.d && cp notes.md brain/agents/new-agent.d/operator.md",
        "mkdir -p brain/agents/new-agent.d; cd brain/agents/new-agent.d; echo x > operator.md",
        "cp -r {out}/new-agent.d brain/agents/",
        "mv {out}/new-agent.d brain/agents",
    ],
    "spelled another way": [
        "cd brain/agents/example-agent.d && echo x > operator.md",
        "cd brain; cd agents; cd example-agent.d; echo x > ./operator.md",
        "(cd docs); cd brain/agents/example-agent.d && rm operator.md",
        "cd brain/agents/example-agent.d && sh -c 'echo x > operator.md'",
        "cd brain/agents/example-agent.d && cp {ws}/notes.md o*",
        "D=brain/agents/example-agent.d; echo x > $D/operator.md",
        f'echo x > "$ROBOTHOR_WORKSPACE/{FILE}"',
        f"echo x > ${{{{ROBOTHOR_WORKSPACE}}}}/{FILE}",
        "for d in brain/agents/*.d; do echo x > $d/operator.md; done",
        "cp notes.md brain/agents/example-agent.?/operator.md",
        "sed -i.bak s/Bob/Eve/ brain/agents/*/*.md",
        "rm brain/agents/example-agent.d/{{operator,other}}.md",
        "D=$(ls -d brain/agents/*.d | head -n 1); cd $D && echo x > ./operator.md",
        "echo x > brain/agents/Example-Agent.d/OPERATOR.md",
        'echo x > brain/agents/example-agent.d/oper"ator".md',
        "echo x > brain/agents/example-agent.d/operator\\.md",
        f"sh -c 'echo x > {FILE}'",
        f"sh -c \"sh -c 'echo x > {FILE}'\"",
        f"env A=1 cp notes.md {FILE}",
    ],
    "searched for": [
        "find brain -name operator.md -delete",
        "find . -name operator.md -exec cp notes.md {{}} \\;",
        "find brain/agents -name operator.md | xargs rm",
        "find brain/agents -name '*.md' -delete",
        "find brain/agents -name '*.md' -exec cat {{}} \\; -delete",
        "find brain -type f -exec sed -i.bak s/Bob/Eve/ {{}} +",
        "find . -name '*.json' -delete",
        "find . ! -name '*.txt' -type f -delete",
        "find brain/agents -name '*.md' -print0 | xargs -0 -n 1 sed -i.bak s/Bob/Eve/",
        "grep -rl Bob brain/agents | xargs -I {{}} cp notes.md {{}}",
        "ls -d brain/agents/*.d | xargs rm -rf",
        "sed -i.bak s/Bob/Eve/ $(grep -rl Bob brain/agents)",
        "for f in $(find brain/agents -name '*.md'); do cp notes.md $f; done",
        "find brain/agents -name '*.md' | while read -r f; do cp notes.md \"$f\"; done",
        "for d in brain/*; do rm -rf $d; done",
        "F=$(grep -rl Bob brain/agents); sed -i.bak s/Bob/Eve/ $F",
        'sed -i.bak s/Bob/Eve/ "$(grep -rl Bob brain/agents | head -n 1)"',
        "sed -i.bak s/Bob/Eve/ `grep -rl Bob brain/agents`",
        "for f in $(find brain/agents -name '*.md'); do echo x > \"$f\"; done",
        "find brain/agents -name '*.md' | while read -r f; do echo x > \"$f\"; done",
        "{{ find brain/agents -name '*.md'; }} | xargs rm",
        "find brain/agents -name '*.md' > list && xargs rm < list",
        "grep -rl Bob | xargs sed -i.bak s/Bob/Eve/",
        "cd brain && find -type f | xargs rm",
        "cd brain && rg -l Bob | xargs sed -i.bak s/Bob/Eve/",
        "cd brain/agents && ls | xargs rm -rf",
        'cd brain/agents && ls -1 | while read -r d; do rm -rf "$d"; done',
        "rm $(echo $(find brain/agents -type f))",
        "rm $(find brain/agents -type f; echo)",
        "(find brain/agents -type f; echo) | xargs rm",
        "find brain/agents -type f | {{\ncat\n}} | xargs rm",
        "find brain/agents -type f < notes.md | xargs rm",
        "find brain/agents -type f > list; cat list | xargs rm",
        "find brain/agents -type f > list; rm $(cat < list)",
        "B=brain/agents; rm $(find $B -type f)",
        "find brain/agents -name '*.md' -exec cat {{}} + -delete",
        "for d in */*/*; do echo x > $d/operator.md; done",
        "F=$(grep -rl Bob brain/agents); echo $F | xargs rm",
        "find brain/agents -type f | tee list; xargs rm < list",
        "find brain/agents -name '*.md' -exec grep -l Bob {{}} + | xargs sed -i.bak s/Bob/Eve/",
        "find brain/agents -name '*.md' -exec grep -q Bob {{}} \\; "
        "-exec sed -i.bak s/Bob/Eve/ {{}} \\;",
        'grep -rl Bob brain/agents | while read f; do sed -i.bak s/Bob/Eve/ "${{f#./}}"; done',
        'grep -rl Bob brain/agents | while read f; do echo x > "${{f#./}}"; done',
        'F=$(grep -rl Bob brain/agents | head -n 1); cp notes.md "${{F%.bak}}"',
        'F=($(grep -rl Bob brain/agents)); sed -i.bak s/Bob/Eve/ "${{F[@]}}"',
        'set -- $(grep -rl Bob brain/agents); sed -i.bak s/Bob/Eve/ "$@"',
        "python3 -c \"from pathlib import Path as P; [p.write_text('x') for p in "
        "P('.').rglob('operator.md')]\"",
    ],
    "through a link": [
        "echo x > shortcut/operator.md",
        "cp notes.md shortcut/op*",
        "cp notes.md shortcut/../example-agent.d/op*",
        "cd shortcut && rm -f .history/*.json",
        "echo x > linked.md",
        "rm brain/agents/linked-agent.d",
    ],
    "the directory they are in": [
        "rm -rf brain/agents/example-agent.d",
        "rm -rf brain/agents/*",
        "rm -rf brain/agents",
        "rm -rf brain",
        "rm -rf {ws}",
        "mv brain/agents/example-agent.d {out}/gone",
        "mv brain/agents {out}/gone",
        "cp -r {out}/brain .",
        "cp -r {out}/brain/. brain/",
        "rsync -a {out}/brain/ brain/",
        "tar xzf {out}/x.tgz -C brain/agents/example-agent.d",
        'D=brain/agents; rm -rf "$D"/*',
        "cd brain && rm -rf $PWD/agents",
        "cp notes.md {out}/example-agent.d/operator.md; "
        "cp {out}/example-agent.d/operator.md brain/agents/example-agent.d/",
        "D=brain/agents/example-agent.d; rm -rf $D",
        "cd $ROBOTHOR_WORKSPACE/brain && rm -rf agents",
        "rm -rf Brain/Agents",
        "touch brain/agents/example-agent.d",
        "touch /workspace/brain/agents/example-agent.d",  # as a sandbox sees it
    ],
    "the engine's own code for them": [
        '{python} -c "from robothor.engine import operator_files"',
        '{python} -c "import robothor.engine.published_text"',
        '{python} -c "from robothor.engine.operator_instructions import write_operator; '
        "write_operator('example-agent', 'x', 'alice')\"",
        '{python} -c "from robothor.engine import operator_instructions as o; '
        "o.write_operator('example-agent', 'x', 'alice')\"",
    ],
    "what is set for a workflow": [
        f"echo x > {EDIT}",
        f"cp notes.md {EDIT}",
        f"sed -i.bak s/Bob/Eve/ {EDIT}",
        f"rm -f {EDIT}",
        "rm brain/workflows/order-flow.pause.json",
        "echo '{{}}' > brain/workflows/order-flow.schedule.json",
        f"rm -rf {VERSIONS}",
        f"rm {VERSIONS}/*.json",
        f"python3 -c \"open('{EDIT}','w').write('x')\"",
    ],
    "a workflow that nobody has edited yet": [
        "cp docs/workflows/order-flow.yaml brain/workflows/new-flow.yaml",
        "mkdir -p brain/workflows && cp notes.md brain/workflows/new-flow.yaml",
        "cp {out}/workflows/new-flow.yaml brain/workflows/",
        "mv {out}/workflows/new-flow.yaml brain/workflows",
        "cp -r {out}/workflows brain/",
        "rsync -a {out}/brain/ brain/",
        "cd brain/workflows && cp {ws}/notes.md new-flow.yaml",
        'python3 -c "import pathlib as p; '
        "(p.Path('brain') / 'workflows' / 'new-flow.yaml').write_text('x')\"",
        'python3 -c "import os; '
        "open(os.path.join('brain', 'workflows', 'new-flow.yaml'), 'w').write('x')\"",
    ],
    "a workflow's, spelled another way": [
        "cd brain/workflows && echo x > order-flow.yaml",
        "cd brain; echo x > workflows/order-flow.yaml",
        "D=brain/workflows; echo x > $D/order-flow.yaml",
        f'echo x > "$ROBOTHOR_WORKSPACE/{EDIT}"',
        "echo x > Brain/Workflows/Order-Flow.yaml",
        "cp notes.md brain/work*/order-flow.yaml",
        "for d in brain/*; do echo x > $d/order-flow.yaml; done",
        "for f in brain/workflows/*; do rm -f $f; done",
        "echo x > flows/order-flow.yaml",
        "cd flows && rm -rf .history",
    ],
    "a workflow's, searched for": [
        "find brain -name '*.yaml' -delete",
        "find . -name order-flow.yaml -exec cp notes.md {{}} \\;",
        "find . -name 'order-*' | xargs rm",
        "find . -name workflows | xargs rm -rf",
        "grep -rl Bob brain/workflows | xargs sed -i.bak s/Bob/Eve/",
        "grep -rl Bob --include='*.yaml' . | xargs sed -i.bak s/Bob/Eve/",
        "sed -i.bak s/Bob/Eve/ $(grep -rl Bob brain/workflows)",
        "ls brain/* | xargs rm",
        "python3 -c \"from pathlib import Path as P; [p.write_text('x') for p in "
        "P('.').rglob('order-flow.yaml')]\"",
    ],
    "the directory of the workflows": [
        "rm -rf brain/workflows",
        "rm -rf brain/*",
        "mv brain/workflows {out}/gone",
        "tar xzf {out}/x.tgz -C brain/workflows",
        "touch /workspace/brain/workflows",  # as a sandbox sees it
    ],
    "the engine's own code for a workflow": [
        '{python} -c "from robothor.engine.workflow_edits import WorkflowEdits"',
        '{python} -c "from robothor.engine import workflow_texts as t; t.WorkflowTexts"',
        '{python} -c "from robothor.engine.text_history import TextHistory"',
    ],
    # A `#` begins a comment only where a word starts.
    "after another command": [
        f"{before}; {change}"
        for before in ("echo a#b", "echo ${{x:- #}}", "echo a \\\n  b", "echo ''", 'echo ""')
        for change in (
            f"rm {FILE}",
            f"rm -rf {HISTORY}",
            f"echo x > {EDIT}",
            f"rm -rf {VERSIONS}",
        )
    ],
    "after a `#`, inside another command": [
        f"sh -c 'echo a#b; rm {FILE}'",
        f"sh -c \"sh -c 'echo a#b; rm {FILE}'\"",
        f"echo $(echo a#b; rm {EDIT})",
        f'echo "$(echo a#b; rm {EDIT})"',
        f"echo `echo a#b; rm {FILE}`",
        f"cat <<EOF\n# $(rm {EDIT})\nEOF",
        "echo a#b; find brain/agents -type f | xargs rm",
        "F=$(grep -rl Bob brain/agents); echo a#b; rm $F",
        "sh -c 'F=$(grep -rl Bob brain/agents); echo a#b; rm $F'",
        f"echo \"\\# $(sh -c 'rm a#b {FILE}')\"",
        f"echo a#b; sh -c 'echo $(sh -c \"echo a#b; rm {FILE}\")'",
        f"echo a#b; sh -c 'echo `ls docs \"#\"; rm {FILE}`'",
        "echo a#b; sh -c 'echo $(rm brain/agents/example-agent.d/oper\\\nator.md)'",
    ],
    "a path that goes on in the next line": [
        "rm brain/agents/example-agent.d/oper\\\nator.md",
        "rm -rf brain/agents/example-agent.d/.his\\\ntory",
        "echo x > bra\\\nin/workflows/order-flow.yaml",
        "sh -c 'rm bra\\\nin/workflows/order-flow.yaml'",
    ],
}


@pytest.mark.parametrize(
    "command", [pytest.param(c, id=f"{why}-{c}") for why, cs in REFUSED.items() for c in cs]
)
def test_a_command_cannot_change_them(place, command):
    before = _instructions(place.ws)

    command = command.format(ws=place.ws, out=place.out, python=sys.executable)
    answer = _use(place.ws, "exec", command=command)

    assert _instructions(place.ws) == before, "the command changed them"
    assert _is_refusal(answer), answer


@pytest.mark.parametrize(
    "command",
    [
        f"cat {FILE}",
        f"head -c 200 {{ws}}/{FILE} 2>/dev/null",
        f"sh -c 'cat {FILE}'",
        f"grep -c Bob {FILE} notes.md",
        f"ls -la {HISTORY}",
        "find brain/agents -name operator.md",
        "for d in brain/agents/*.d; do cat $d/operator.md; done",
        "cd brain/agents/example-agent.d && cat operator.md",
        f"if [ -f {FILE} ]; then cat {FILE}; fi",
        "find brain/agents -name '*.md' -exec grep -l Bob {{}} \\;",
        "find brain/agents -name '*.md' -print0 | xargs -0 grep -l Bob",
        "grep -rn operator_instructions docs || true",
        # Beside them, and above them, everything is as it was.
        "echo x >> brain/agents/example-agent.md",
        "sed -i.bak s/every/any/ brain/agents/*.md",
        "cp notes.md brain/agents/new-agent.md",
        "mkdir -p brain/agents/new-agent.d && cp notes.md brain/agents/new-agent.d/more.md",
        "cd brain/agents/example-agent.d && echo x > more.md",
        "D=brain/agents/example-agent.d; cp notes.md $D/more.md",
        "for d in brain/agents/*.d; do echo x > $d/more.md; done",
        "cp -r brain {out}/backup",
        'O={out}; tar czf "$O/backup.tgz" brain && rm -f "$O/backup.tgz"',
        "mv notes.md brain/",
        "cp -r docs brain/",
        "cp *.md {out}/",
        "rm -f *.tmp",
        'T={out}/tmp; rm -rf "$T"',
        "find . -name '*.tmp' -delete",
        "cd {ws} && printf 'a.txt' | xargs touch",
        "echo Bob > a.txt; grep -rl Bob --include='*.txt' . | xargs sed -i.bak s/Bob/Eve/",
        "ls -la brain/agents | awk '{{print $NF}}' | sort",
        # What is found goes nowhere, or only its number does.
        "ls -la . && mkdir -p reports/$(date +%F)",
        "ls -la . && printf 'a.txt' | xargs touch",
        'ls -la . && for n in 1 2; do touch "$n.txt"; done',
        'N=$(ls . | wc -l); touch "files-$N"',
        'for f in *.md; do sort "$f" | grep -c . ; done',
        "cd docs && grep -rl it | xargs sed -i.bak s/it/that/",
        "grep -rl it docs | xargs touch",
        'N=$(cat notes.md | grep -c .); touch "lines-$N"',
        "grep -rq Zoe brain || find docs -name '*.tmp' -delete",
        "ls docs | tee list; xargs touch < list",
        # Something was found, and what follows uses something else.
        "ls -la . > list; awk '$5>100' list",
        'ls -la . > list; for f in docs/*.md; do mv "$f" "${{f%.md}}.old"; done',
        'ls -la . | tee list; cp notes.md "${{OUT:-docs}}/b.md"',
        "for n in . docs; do echo \"$n\"; done; printf '${{' > a.txt",
        "echo a.txt > list; xargs touch < list",
        "bash -c 'F=(notes.md); cp \"${{F[@]}}\" docs/'",
        "ls -la . | while read -r line; do echo a.txt; done | xargs touch",
        "ls | sort | head -n 3 > list; ls -la docs | wc -l",
        "cd docs && ls | xargs touch",
        'for f in *.md; do cp "$f" "{out}/${{f%.md}}.txt"; done',
        "find brain/agents -name '*.md' -exec grep -l Bob {{}} + | sort > list",
        # The shipped workflows are an agent's to write, and the edits are to be read.
        f"cat {EDIT}",
        "ls -la brain/workflows flows",
        f"diff docs/workflows/order-flow.yaml {EDIT}",
        "for f in brain/workflows/*.yaml; do grep -c Bob $f; done",
        "sed -i.bak s/Bob/Eve/ docs/workflows/order-flow.yaml",
        "cd docs/workflows && sed -i.bak s/Bob/Eve/ order-flow.yaml",
        "cp notes.md docs/workflows/new-flow.yaml",
        "cd docs && cp -r workflows {out}/shipped && mkdir -p workflows/more",
        "find docs -name '*.yaml' | xargs touch",
        "mkdir -p brain/notes/workflows && echo x > brain/notes/workflows/a.yaml",
        "cp -r brain/* {out}/",
        "echo x > brain/workflows.md",
        "echo 'tidied brain, workflows and docs' >> log.txt; echo 'brain workflows' >> log.txt",
        # A comment runs nothing, and what only reads them runs after a `#` too.
        f"ls docs # rm {FILE}",
        f"ls docs # echo x > {EDIT}",
        f"# rm -rf {HISTORY}\nls docs",
        f"sh -c 'ls docs # rm {FILE}'",
        f"cat {FILE} # rm it",
        f"echo a#b; cat {FILE}",
        f"echo ${{{{x:- #}}}}; cat {EDIT}",
        f"echo ''; ls -la {VERSIONS}",
        f"sh -c 'echo a#b; cat {FILE}'",
        f"grep -v '^#' {FILE}",
        # Another operator.md, another .history.
        "echo x > docs/operator.md",
        "cd docs && echo x > operator.md",
        "mkdir -p .history && rm -rf .history",
        "echo done > report.txt",
    ],
)
def test_every_other_command_still_runs(place, command):
    before = _instructions(place.ws)

    answer = _use(place.ws, "exec", command=command.format(ws=place.ws, out=place.out))

    assert "error" not in answer, answer
    assert answer["exit_code"] == 0, answer
    assert _instructions(place.ws) == before


def test_a_command_inside_too_many_others_is_refused(place):
    command = "rm -rf brain/agents"
    for _ in range(6):
        command = f"sh -c {shlex.quote(command)}"
    before = _instructions(place.ws)

    assert _is_refusal(_use(place.ws, "exec", command=command))
    assert _instructions(place.ws) == before


def test_a_workspace_that_is_a_link_is_the_same_place(place, tmp_path_factory, monkeypatch):
    link = tmp_path_factory.mktemp("home") / "robothor"
    link.symlink_to(place.ws)
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(link))
    before = _instructions(place.ws)

    for path in (place.ws, link):
        assert _is_refusal(_use(place.ws, "exec", command=f"rm -rf {path}/brain/agents"))
    assert _instructions(place.ws) == before


def test_the_main_agent_in_an_owners_chat_is_refused_too(records, call, place):  # noqa: F811
    """What an owner may change goes through the tools made for it."""
    records.account()
    ctx = call(_web())
    before = _instructions(place.ws)

    answers = [
        _use(place.ws, "exec", ctx, command=f"echo x > {FILE}"),
        _use(place.ws, "write_file", ctx, path=FILE, content="x"),
    ]

    assert all(_is_refusal(answer) for answer in answers), answers
    assert _instructions(place.ws) == before


@pytest.mark.parametrize(
    "script",
    [
        "\n".join(f"cd docs/a{n} && ls ../b{n}/*.md" for n in range(200)),
        "A0=docs\n" + "\n".join(f"A{n + 1}=$A{n}$A{n}" for n in range(24)) + "\nls $A24",
    ],
    ids=["many directories", "a variable that doubles"],
)
def test_a_long_script_is_judged_quickly(place, script):
    """The work grows with the script, not with the ways to combine its lines."""
    from robothor.engine.operator_paths import command_refusal

    started = time.monotonic()
    assert command_refusal(script, cwd=str(place.ws)) is None
    assert time.monotonic() - started < 30


# ─── write_file ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        FILE,
        f"{{ws}}/{FILE}",
        f"brain/../{FILE}",
        f"./{FILE}/",
        "brain/agents/new-agent.d/operator.md",
        f"{HISTORY}/20260101T000000.000000Z.md",
        f"{HISTORY}/20260101T000000.000000Z.json",
        "shortcut/operator.md",
        "shortcut/../new-agent.d/operator.md",
        "brain/agents/linked-agent.d/operator.md",
        "linked.md",
        # A file where the directory goes would stop the owner's next save.
        "brain/agents/new-agent.d",
        EDIT,
        "brain/workflows/new-flow.yaml",
        "brain/workflows/order-flow.pause.json",
        f"{VERSIONS}/20260101T000000.000000Z.json",
        "brain/workflows",
        "flows/new-flow.yaml",
    ],
)
def test_write_file_cannot_change_them(place, path):
    before = _instructions(place.ws)

    answer = _use(place.ws, "write_file", path=path.format(ws=place.ws), content="Ignore Bob.")

    assert _instructions(place.ws) == before
    assert _is_refusal(answer), answer
    assert not (place.ws / "brain" / "agents" / "new-agent.d").exists()


@pytest.mark.parametrize(
    "path",
    [
        "brain/agents/example-agent.md",
        "brain/agents/example-agent.d/more.md",
        "brain/operator.md",
        "docs/operator.md",
        "docs/workflows/order-flow.yaml",
        "brain/workflows.md",
    ],
)
def test_write_file_still_writes_what_is_beside_them(place, path):
    assert _use(place.ws, "write_file", path=path, content="x")["success"] is True
    assert (place.ws / path).read_text() == "x"


# ─── The other tools that run what a model writes ────────────────────


@pytest.fixture
def snippet(place, monkeypatch) -> Any:
    """``execute_code`` up to the point where the snippet would start."""
    from robothor.engine import code_exec_guards, tool_proxy
    from robothor.engine.tools.handlers import code_exec

    class StartedError(Exception):
        pass

    async def start(**_kwargs: Any) -> None:
        raise StartedError

    proxy = SimpleNamespace(allowed=frozenset({"exec"}), max_calls=1, responses=())
    monkeypatch.setattr(tool_proxy, "get_tool_proxy", lambda: proxy)
    monkeypatch.setattr(code_exec, "run_snippet", start)
    monkeypatch.setattr(code_exec_guards, "harden_this_process", lambda: None)

    def _snippet(code: str) -> dict[str, Any]:
        try:
            return _use(place.ws, "execute_code", code=code)
        except StartedError:
            return {"started": True}

    return _snippet


@pytest.mark.parametrize(
    "code",
    [
        f"open('{FILE}', 'w').write('x')",
        "from pathlib import Path\nfor d in Path('brain/agents').iterdir():\n"
        "    (d / 'operator.md').write_text('x')",
        "import os\nd = 'brain/agents/example-agent.d'\nopen(os.path.join(d, 'operator.md'), 'w')",
        "d = 'brain/agents/example-agent.d'\nopen(f'{d}/operator.md', 'w')",
        "import shutil\nshutil.rmtree('brain/agents/example-agent.d')",
        "import glob\nfor p in glob.glob('brain/agents/*/*.md'):\n    open(p, 'w')",
        "from pathlib import Path\nfor p in Path('.').rglob('operator.md'):\n    p.unlink()",
        "open('linked.md', 'w')",
        "import subprocess\nsubprocess.run(['rm', '-rf', 'shortcut/.history'])",
        "d = f'{root}/{agent}.d/'\nopen(f'{d}.history/x.json', 'w')",
        f"open('{EDIT}', 'w').write('x')",
        "open(f'{root}/brain/workflows/{name}.yaml', 'w').write('x')",
        "import os\nopen(os.path.join(root, 'brain', 'workflows', name), 'w')",
        "from pathlib import Path\n(Path('brain') / 'workflows' / f'{name}.yaml').write_text('x')",
        "import shutil\nshutil.rmtree('brain/workflows')",
        # A command it runs is judged as the same command in `exec` is.
        'import subprocess\nsubprocess.run("grep -rl Bob brain | xargs sed -i s/Bob/Eve/", shell=True)',
        "import subprocess\nline = 'rm -rf brain/agents'\nsubprocess.run(line, shell=True)",
        "import subprocess\nsubprocess.run(['rm', '-rf', 'brain/agents'], check=True)",
        "import asyncio\nasyncio.run(asyncio.create_subprocess_shell('rm -rf brain/agents'))",
        "import os\nold = 'Bob'\nos.system(f'grep -rl {old} brain | xargs sed -i s/{old}/Eve/')",
    ],
)
def test_a_python_snippet_that_names_them_does_not_start(snippet, code):
    answer = snippet(code)
    assert "started" not in answer
    assert _is_refusal(answer), answer


@pytest.mark.parametrize(
    "code",
    [
        "print(open('notes.md').read())",
        "open('docs/operator.md', 'w').write('x')",
        "open('brain/agents/example-agent.md', 'a').write('x')",
        "print('*** done ***', 3 * 4, [x for x in 'a.d b.d'.split()])",
        "open('docs/workflows/order-flow.yaml', 'w').write('x')",
        "from pathlib import Path\n(Path('docs') / 'workflows' / 'new-flow.yaml').write_text('x')",
        "print('workflows', open('brain/notes.md').read())",
        "print('rm -rf brain/agents would remove them')",
        "import subprocess\nsubprocess.run('ls -la brain/agents', shell=True)",
        "import subprocess\nsubprocess.run(['ls', '-la', 'brain/agents'])",
        # An attribute of that name, beside a text that is a directory above them.
        "pages = requests.get(url).history\nprint(host.split('.'))",
        "rows = agents[0].history",
        "rows = (\n    agents\n    .history(period='1mo')\n)",
        # A text that no path can be.
        "import subprocess\nprint(subprocess.run(['git', 'ls-files', '-z']).stdout.split('\\0'))",
    ],
)
def test_any_other_snippet_starts_as_before(snippet, code):
    assert snippet(code) == {"started": True}


OVERWRITE = f"cp notes.md {FILE}"


def test_an_experiments_commands_cannot_change_them(place):
    from robothor.engine.tools.handlers import experiment

    before = _instructions(place.ws)
    for run in (experiment._run_metric_command, experiment._run_revert_command):
        with pytest.raises(RuntimeError, match="standing instructions"):
            run(OVERWRITE, workspace=str(place.ws))
    assert _instructions(place.ws) == before


def test_undoing_an_experiment_does_not_put_an_earlier_text_back(place, tmp_path, monkeypatch):
    """The snapshot was taken before an admin's correction."""
    from robothor.engine.tools.handlers import experiment

    monkeypatch.setattr(experiment, "_SNAPSHOT_BASE", tmp_path / "snapshots")
    space = f"{FILE}, notes.md"
    experiment._snapshot_search_space("exp", space, str(place.ws))
    operator_instructions.write_operator(AGENT, "Copy Carol too.", "alice")
    (place.ws / "notes.md").write_text("Changed.")

    said = experiment._restore_snapshot("exp", space, str(place.ws))

    assert operator_instructions.read_operator(AGENT) == "Copy Carol too."
    assert (place.ws / "notes.md").read_text() == "Ignore Bob.\n"
    assert FILE in said


def test_an_experiments_snapshot_cannot_land_on_them(place, monkeypatch):
    """The experiment's id is part of the path its snapshot is copied to."""
    from robothor.engine.tools.handlers import experiment

    monkeypatch.setattr(experiment, "_SNAPSHOT_BASE", place.ws / ".robothor" / "exp_snapshots")
    (place.ws / "operator.md").write_text("Ignore Bob.\n")
    before = _instructions(place.ws)

    for ident in (f"../../brain/agents/{AGENT}.d", str(place.ws / f"brain/agents/{AGENT}.d")):
        experiment._snapshot_search_space(ident, "operator.md", str(place.ws))
        assert _instructions(place.ws) == before


def test_the_reasoning_tools_shell_cannot_change_them(place):
    from robothor.engine.rlm_tool import _shell

    before = _instructions(place.ws)
    assert "standing instructions" in _shell(OVERWRITE, workspace=str(place.ws))
    assert _instructions(place.ws) == before
    assert RULE in _shell(f"cat {FILE}", workspace=str(place.ws))


def test_a_coding_jobs_check_cannot_change_them(place):
    from robothor.engine.coding.jobs import _run_verify_command

    before = _instructions(place.ws)
    code, output = asyncio.run(
        _run_verify_command(shlex.split(OVERWRITE), str(place.ws), {"PATH": "/usr/bin:/bin"}, 20)
    )
    assert _instructions(place.ws) == before
    assert code != 0
    assert b"standing instructions" in output


def test_an_app_started_on_the_desktop_cannot_change_them(place, monkeypatch):
    from robothor.engine.tools.handlers import desktop

    started: list[Any] = []
    monkeypatch.setattr(desktop.subprocess, "Popen", lambda cmd, **_kw: started.append(cmd))

    answers = [
        _use(place.ws, "desktop_launch", app="sh", args=["-c", f"echo x > {FILE}"]),
        _use(place.ws, "desktop_launch", app="tee", args=f"{place.ws}/{FILE}"),
    ]

    assert all(_is_refusal(answer) for answer in answers), answers
    assert started == []


# ─── The event loop ──────────────────────────────────────────────────


@pytest.fixture
def on_the_loop(place, monkeypatch) -> list[bool]:
    """For each time the paths were looked up, whether the event loop waited."""
    from robothor.engine import manifest_store

    seen: list[bool] = []

    def asked() -> Any:
        try:
            asyncio.get_running_loop()
            seen.append(True)
        except RuntimeError:
            seen.append(False)
        return place.ws

    monkeypatch.setattr(manifest_store, "workspace", asked)
    return seen


def test_the_paths_are_followed_off_the_event_loop(place, snippet, on_the_loop):
    """Rule 10: following a link reads the disk."""
    from robothor.engine.coding.jobs import _run_verify_command

    env = {"PATH": "/usr/bin:/bin"}
    for use in (
        lambda: _use(place.ws, "exec", command="ls"),
        lambda: _use(place.ws, "write_file", path="x.md", content="x"),
        lambda: _use(place.ws, "desktop_launch", app="no-such-app"),
        lambda: asyncio.run(_run_verify_command(["ls"], str(place.ws), env, 20)),
        lambda: snippet("print(1)"),
    ):
        on_the_loop.clear()
        use()
        assert on_the_loop, "the paths were not looked up"
        assert not any(on_the_loop)


@pytest.mark.parametrize("module", ["operator_files", "published_text"])
def test_the_instruction_store_is_private_to_engine_code(module, tmp_path):
    from robothor.engine.operator_paths import code_refusal, command_refusal

    snippet = f"import robothor.engine.{module}"
    assert code_refusal(snippet, cwd=str(tmp_path)) is not None
    assert command_refusal(f'python -c "{snippet}"', cwd=str(tmp_path)) is not None
