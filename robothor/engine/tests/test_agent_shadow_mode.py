"""An agent's mode: ``off``, ``shadow`` or ``live``.

A new agent runs beside today's work before it is allowed to act. In
``shadow`` it reasons and calls its tools as normal -- reads and internal
records happen -- but any tool that acts OUTSIDE the platform (a message to a
person, a write in an external system) is not executed: the call and its full
arguments are recorded on the run step, and the model is told plainly that it
was recorded in shadow. ``off`` does not run the agent at all, and says so.
``live`` is today's behaviour and the default when nothing is set.

The mode belongs to the agent: an operator flips it per agent in the runtime
project-override file without a release, a sub-agent of a shadow agent can
only be as cautious or more, and a workflow ``tool`` step (no agent) is not
affected.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine import agent_mode
from robothor.engine.models import AgentConfig, DeliveryMode, RunStatus
from robothor.engine.runner import AgentRunner
from robothor.engine.tools import outward

AGENT = "test-agent"


# ─── fixtures ────────────────────────────────────────────────────────


def _config(mode: str = "live", tools: list[str] | None = None) -> AgentConfig:
    return AgentConfig(
        id=AGENT,
        name="Test Agent",
        description="A test agent",
        model_primary="openrouter/test/model",
        model_fallbacks=[],
        timeout_seconds=30,
        delivery_mode=DeliveryMode.NONE,
        tools_allowed=tools or ["probe_send", "probe_read"],
        tools_denied=[],
        instruction_file="",
        bootstrap_files=[],
        mode=mode,
    )


class _Handlers:
    """Fake tool handlers that remember what actually ran."""

    def __init__(self) -> None:
        self.ran: list[tuple[str, dict[str, Any]]] = []

    def table(self) -> dict[str, Any]:
        async def send(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
            self.ran.append(("probe_send", args))
            return {"sent": True}

        async def read(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
            self.ran.append(("probe_read", args))
            return {"rows": []}

        return {"probe_send": send, "probe_read": read}


@pytest.fixture
def handlers(monkeypatch: pytest.MonkeyPatch) -> _Handlers:
    """Route `_execute_tool` to fake handlers, with `probe_send` declared outward
    by a plugin and the database-backed admission steps stood down."""
    from robothor.engine.runtime import effect_dispatch
    from robothor.engine.tools import dispatch

    fake = _Handlers()
    monkeypatch.setattr(dispatch, "_get_handlers", fake.table)
    monkeypatch.setattr(dispatch, "_runtime_denial", AsyncMock(return_value=None))

    async def _invoke(name: str, args: Any, ctx: Any, run: Any) -> Any:
        return await run()

    monkeypatch.setattr(effect_dispatch, "invoke", _invoke)
    monkeypatch.setattr(outward, "plugin_outward_tools", lambda: frozenset({"probe_send"}))
    registry = MagicMock()
    registry.get_adapter_route.return_value = None
    monkeypatch.setattr("robothor.engine.tools.get_registry", lambda: registry)
    monkeypatch.setattr(outward, "_adapter_route", lambda name: None)
    return fake


async def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    from robothor.engine.tools.dispatch import _execute_tool

    return await _execute_tool(
        name, args, agent_id=AGENT, tenant_id="test-tenant", user_role="service"
    )


# ─── what is outward ─────────────────────────────────────────────────


class TestClassification:
    def test_builtin_sends_and_external_writes_are_outward(self):
        from robothor.engine.tools.constants import OUTWARD_TOOLS

        for name in (
            "gws_gmail_send",
            "gws_gmail_reply",
            "gws_chat_send",
            "gws_calendar_create",
            "jira_create_issue",
            "github_create_review",
            "git_push",
            "make_call",
            "mcp_call_tool",
            "run_workflow",
        ):
            assert name in OUTWARD_TOOLS, name

    def test_no_outward_tool_is_also_read_only(self):
        from robothor.engine.tools.constants import OUTWARD_TOOLS, READONLY_TOOLS

        assert not OUTWARD_TOOLS & READONLY_TOOLS

    def test_every_outward_tool_is_a_registered_tool(self):
        from robothor.engine.tools.constants import OUTWARD_TOOLS
        from robothor.engine.tools.dispatch import builtin_handlers

        assert set(builtin_handlers()) >= OUTWARD_TOOLS, OUTWARD_TOOLS - set(builtin_handlers())

    def test_internal_records_are_not_outward(self):
        for name in (
            "create_task",
            "create_note",
            "create_message",
            "store_memory",
            "memory_block_write",
            "kb_upsert_document",
            "send_agent_message",
            "send_notification",
            "spawn_agent",
            "web_fetch",
            "web_search",
            "read_file",
        ):
            assert not outward.is_outward(name, {}), name

    def test_a_remote_write_from_the_shell_is_outward_a_local_command_is_not(self):
        assert outward.is_outward("exec", {"command": "curl -X POST https://api.example.com/x"})
        assert not outward.is_outward("exec", {"command": "ls -la"})
        assert not outward.is_outward("exec", {"command": "curl https://example.com/page"})

    @pytest.mark.parametrize(
        "command",
        [
            "git push origin feature-x",
            "git -C repo push --force-with-lease",
            "gh pr create --title t --body b",
            "gh pr comment 12 --body done",
            "gh issue create -t x -b y",
            "gh api -X POST repos/o/r/issues",
            "ssh host deploy.sh",
            "scp report.pdf host:/tmp/",
            "rsync -a out/ user@host:/srv/",
            "sendmail bob@example.com < msg.txt",
            "mail -s hi bob@example.com < msg.txt",
            "somecli gmail send --to bob@example.com --body hi",
        ],
    )
    def test_a_shell_send_without_an_http_verb_is_outward(self, command):
        assert outward.is_outward("exec", {"command": command}), command

    @pytest.mark.parametrize(
        "code",
        [
            "import smtplib\nsmtplib.SMTP('mail').sendmail('a', ['b'], 'hi')",
            "import urllib.request as u\nu.urlopen(u.Request(url, data=b'x'))",
            "from urllib.request import urlopen\nurlopen(url, data=body)",
            'subprocess.run(["git", "push", "origin", "main"])',
            "subprocess.run(['ssh', 'host', 'deploy.sh'])",
            'subprocess.check_call(["gh", "pr", "create", "--title", "t"])',
            'subprocess.run(["/usr/bin/scp", "out.pdf", "host:/tmp/"])',
        ],
    )
    def test_a_python_send_is_outward(self, code):
        assert outward.is_outward("execute_code", {"code": code}), code

    @pytest.mark.parametrize(
        "command",
        ["ls -la", "git status", "git log --oneline", "gh pr view 12", "gh pr list", "cat a.txt"],
    )
    def test_a_local_or_read_shell_command_runs(self, command):
        assert not outward.is_outward("exec", {"command": command}), command

    def test_the_review_suite_that_posts_is_outward(self):
        from robothor.engine.tools.constants import OUTWARD_TOOLS

        assert {"pr_review_finalize", "pr_review_work"} <= OUTWARD_TOOLS

    def test_every_external_side_effect_tool_is_classified(self):
        """The benchmark sandbox's list of tools that reach outside the
        database is the other place core names external effects. Each member is
        outward here, or named below with the reason it is not, so the two lists
        cannot drift apart unnoticed."""
        from robothor.engine.benchmark_sandbox import EXTERNAL_SIDE_EFFECT_TOOLS
        from robothor.engine.tools.constants import (
            CALENDAR_READ_TOOLS,
            CHAT_READ_TOOLS,
            MAIL_READ_TOOLS,
            OUTWARD_TOOLS,
        )

        not_outward = {
            # judged per call (tools/outward.py)
            "exec",
            # reads: the workspace read tools, the review status poll
            *MAIL_READ_TOOLS,
            *CALENDAR_READ_TOOLS,
            *CHAT_READ_TOOLS,
            "pr_review_status",
            "desktop_screenshot",
            # local to this host: files, skills text, the coding job's worktree
            "invoke_skill",
            "write_file",
            "edit_file",
            "append_file",
            "claude_code_start",
            "claude_code_status",
            "claude_code_wait",
            "claude_code_followup",
            "claude_code_cancel",
            "claude_code_repo_prepare",
            "pr_review_intake",
            "pr_review_prepare",
            "enroll_face",
            # a child run inherits shadow (agent_mode.py)
            "spawn_agent",
            "spawn_agents",
            # the platform's own records
            "send_notification",
            "store_memory",
            "memory_block_write",
            "append_to_block",
            "record_resolution",
            "leave_breadcrumb",
            "record_procedure",
            "report_procedure_outcome",
            "log_interaction",
            "vault_put",
            "vault_delete",
            # not registered tools
            "message",
            "send_message",
            "browser_navigate",
            "speak",
        }
        unclassified = EXTERNAL_SIDE_EFFECT_TOOLS - OUTWARD_TOOLS - not_outward
        assert not unclassified, f"classify these as outward or say why not: {sorted(unclassified)}"

    def test_a_plugin_declared_tool_is_outward(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(outward, "plugin_outward_tools", lambda: frozenset({"probe_send"}))
        monkeypatch.setattr(outward, "_adapter_route", lambda name: None)
        assert outward.is_outward("probe_send", {})
        assert not outward.is_outward("probe_read", {})


# ─── the gate at dispatch ────────────────────────────────────────────


class TestDispatchGate:
    async def test_outward_tool_in_shadow_is_not_executed_and_says_so(self, handlers):
        with agent_mode.mode_scope(agent_mode.SHADOW):
            result = await _call("probe_send", {"to": "alice@example.com", "body": "hi"})
        assert handlers.ran == []
        assert result == {
            "shadow": True,
            "recorded": True,
            "executed": False,
            "tool": "probe_send",
            "note": agent_mode.SHADOW_NOTE,
        }
        assert "error" not in result

    async def test_the_same_tool_in_live_executes(self, handlers):
        with agent_mode.mode_scope(agent_mode.LIVE):
            result = await _call("probe_send", {"to": "alice@example.com"})
        assert handlers.ran == [("probe_send", {"to": "alice@example.com"})]
        assert result == {"sent": True}

    async def test_outside_any_agent_run_nothing_is_held(self, handlers):
        """A workflow tool step dispatches with no agent mode bound."""
        assert agent_mode.current_mode() is None
        await _call("probe_send", {"to": "alice@example.com"})
        assert handlers.ran == [("probe_send", {"to": "alice@example.com"})]

    async def test_a_non_outward_tool_runs_in_shadow(self, handlers):
        with agent_mode.mode_scope(agent_mode.SHADOW):
            result = await _call("probe_read", {"q": "x"})
        assert handlers.ran == [("probe_read", {"q": "x"})]
        assert result == {"rows": []}


# ─── the mode: manifest, operator override, inheritance ─────────────


class TestModeResolution:
    def test_manifest_mode_defaults_to_live(self):
        from robothor.engine.config import manifest_to_agent_config

        cfg = manifest_to_agent_config({"id": AGENT, "name": "x"})
        assert cfg.mode == agent_mode.LIVE

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("shadow", "shadow"),
            ("live", "live"),
            ("off", "off"),
            (False, "off"),
            ("Shadow", "shadow"),
        ],
    )
    def test_manifest_mode_is_read(self, raw, expected):
        from robothor.engine.config import manifest_to_agent_config

        assert manifest_to_agent_config({"id": AGENT, "name": "x", "mode": raw}).mode == expected

    def test_an_unreadable_mode_fails_cautious(self):
        assert agent_mode.normalize_mode("lvie") == agent_mode.SHADOW

    def test_unquoted_off_in_a_manifest_file_loads_as_off(self, tmp_path: Path):
        from robothor.engine.config import load_agent_config

        (tmp_path / f"{AGENT}.yaml").write_text(f"id: {AGENT}\nname: x\nmode: off\n")
        cfg = load_agent_config(AGENT, tmp_path)
        assert cfg is not None
        assert cfg.mode == agent_mode.OFF
        from robothor.engine.manifest_schema import errors, validate

        for value in ("off", "shadow", "live"):
            issues = errors(validate({"id": AGENT, "name": "x", "mode": value}))
            assert not [i for i in issues if i.path == "mode"], issues
        assert [i for i in errors(validate({"mode": "sometimes"})) if i.path == "mode"]

    def test_the_operator_file_flips_the_mode_without_touching_the_manifest(self, tmp_path: Path):
        robothor_dir = tmp_path / ".robothor"
        robothor_dir.mkdir()
        (robothor_dir / "config.yaml").write_text(f"{AGENT}:\n  mode: live\n")
        assert agent_mode.resolve_mode(_config("shadow"), tmp_path) == agent_mode.LIVE

    def test_the_operator_file_all_entry_applies_and_the_agent_entry_wins(self, tmp_path: Path):
        robothor_dir = tmp_path / ".robothor"
        robothor_dir.mkdir()
        (robothor_dir / "config.yaml").write_text(
            f"_all:\n  mode: shadow\n{AGENT}:\n  mode: live\nother:\n  mode: live\n"
        )
        assert agent_mode.resolve_mode(_config("live"), tmp_path) == agent_mode.LIVE
        (robothor_dir / "config.yaml").write_text("_all:\n  mode: shadow\n")
        assert agent_mode.resolve_mode(_config("live"), tmp_path) == agent_mode.SHADOW

    @pytest.mark.parametrize(
        ("before", "after"),
        [("live", "shadow"), ("shadow", "live"), ("live", '"off"'), ("shadow", '"off"')],
    )
    def test_an_edit_with_an_unchanged_mtime_is_seen(self, tmp_path: Path, before, after):
        cfg = tmp_path / ".robothor" / "config.yaml"
        cfg.parent.mkdir()
        cfg.write_text(f"{AGENT}:\n  mode: {before}\n")
        stamp = cfg.stat()
        assert agent_mode.operator_mode(AGENT, tmp_path) == before
        cfg.write_text(f"{AGENT}:\n  mode: {after}\n")
        os.utime(cfg, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert cfg.stat().st_mtime_ns == stamp.st_mtime_ns
        assert agent_mode.operator_mode(AGENT, tmp_path) == after.strip('"')

    @pytest.mark.parametrize("content", ["{{{ not yaml", "- a\n- list\n", f"{AGENT}: shadow\n"])
    def test_a_malformed_operator_file_fails_cautious(self, tmp_path: Path, content):
        """The file exists, so the operator meant something; what cannot be read
        runs in shadow, the documented cautious mode, and never loosens off."""
        cfg = tmp_path / ".robothor" / "config.yaml"
        cfg.parent.mkdir()
        cfg.write_text(content)
        assert agent_mode.resolve_mode(_config("live"), tmp_path) == agent_mode.SHADOW
        assert agent_mode.resolve_mode(_config("off"), tmp_path) == agent_mode.OFF

    def test_an_unreadable_operator_file_fails_cautious(self, tmp_path: Path):
        cfg = tmp_path / ".robothor" / "config.yaml"
        cfg.parent.mkdir()
        cfg.write_text(f"{AGENT}:\n  mode: live\n")
        cfg.chmod(0)
        try:
            if os.access(cfg, os.R_OK):
                pytest.skip("running as a user that can read a mode-000 file")
            assert agent_mode.resolve_mode(_config("live"), tmp_path) == agent_mode.SHADOW
        finally:
            cfg.chmod(0o600)

    def test_the_mode_never_comes_from_the_cached_project_layer(self, tmp_path: Path):
        """The operator deletes a `live` entry, falling back to a `shadow`
        manifest, at an unchanged mtime: the next run must be shadow, not live
        for as long as the cached project layer lags."""
        from robothor.engine.config import load_agent_config

        manifests = tmp_path / "agents"
        manifests.mkdir()
        (manifests / f"{AGENT}.yaml").write_text(
            f"id: {AGENT}\nname: x\ndescription: shipped\nmode: shadow\n"
        )
        cfg_file = tmp_path / ".robothor" / "config.yaml"
        cfg_file.parent.mkdir()
        cfg_file.write_text(f"{AGENT}:\n  mode: live\n  description: operator\n")
        stamp = cfg_file.stat()

        warm = load_agent_config(AGENT, manifests, workspace=tmp_path)  # cache is warm
        assert warm is not None
        assert warm.mode == agent_mode.SHADOW, "the project layer must not set the mode"
        assert warm.description == "operator", "every other project key still applies"
        assert agent_mode.resolve_mode(warm, tmp_path) == agent_mode.LIVE

        cfg_file.write_text(f"{AGENT}:\n  description: operator\n")
        os.utime(cfg_file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        again = load_agent_config(AGENT, manifests, workspace=tmp_path)
        assert again is not None
        assert agent_mode.resolve_mode(again, tmp_path) == agent_mode.SHADOW

    def test_no_operator_file_leaves_the_manifest(self, tmp_path: Path):
        assert agent_mode.resolve_mode(_config("live"), tmp_path) == agent_mode.LIVE
        assert agent_mode.resolve_mode(_config("shadow"), tmp_path) == agent_mode.SHADOW

    def test_nothing_set_anywhere_is_live(self, tmp_path: Path):
        assert agent_mode.resolve_mode(AgentConfig(id=AGENT, name="x"), tmp_path) == agent_mode.LIVE

    def test_a_child_of_a_shadow_run_is_shadow_even_when_it_says_live(self):
        assert agent_mode.effective_mode(agent_mode.LIVE, agent_mode.SHADOW) == agent_mode.SHADOW
        assert agent_mode.effective_mode(agent_mode.SHADOW, agent_mode.LIVE) == agent_mode.SHADOW
        assert agent_mode.effective_mode(agent_mode.OFF, agent_mode.SHADOW) == agent_mode.OFF
        assert agent_mode.effective_mode(agent_mode.LIVE, None) == agent_mode.LIVE

    async def test_a_spawned_run_inherits_shadow(self, tmp_path: Path):
        with agent_mode.mode_scope(agent_mode.SHADOW):
            entered = await agent_mode.enter_run_mode(_config("live"), tmp_path)
            assert entered == agent_mode.SHADOW
            assert agent_mode.current_mode() == agent_mode.SHADOW


# ─── the runner ──────────────────────────────────────────────────────


@pytest.fixture
def runner(engine_config):
    with patch("robothor.engine.runner.get_registry") as mock_reg:
        registry = MagicMock()
        registry.build_for_agent.return_value = [
            {"type": "function", "function": {"name": "probe_send"}},
            {"type": "function", "function": {"name": "probe_read"}},
        ]
        registry.get_tool_names.return_value = ["probe_send", "probe_read"]
        mock_reg.return_value = registry
        r = AgentRunner(engine_config)
        r.registry = registry

        async def _execute(name: str, args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            from robothor.engine.tools.dispatch import _execute_tool

            kwargs.pop("timeout", None)
            return await _execute_tool(name, args, **kwargs)

        registry.execute = AsyncMock(side_effect=_execute)
        yield r


def _tool_call(name: str, args: dict[str, Any]) -> MagicMock:
    tc = MagicMock()
    tc.id = "call_1"
    tc.function.name = name
    tc.function.arguments = json.dumps(args)
    return tc


async def _run(runner: AgentRunner, cfg: AgentConfig, responses: list[Any]) -> Any:
    calls = iter(responses)

    async def completion(**kwargs: Any) -> Any:
        return next(calls)

    llm = AsyncMock(side_effect=completion)
    with (
        patch("robothor.engine.runner.create_run"),
        patch("robothor.engine.runner.update_run"),
        patch("robothor.engine.run_finalizer.create_step"),
        patch("litellm.acompletion", llm),
    ):
        run = await runner.execute(AGENT, "do the thing", agent_config=cfg)
    return run, llm


class TestRunner:
    async def test_a_shadow_run_records_the_outward_call_with_full_arguments(
        self, runner, handlers, mock_litellm_response
    ):
        long_body = "x" * 9000  # well past every output truncation limit
        args = {"to": "alice@example.com", "body": long_body}
        first = mock_litellm_response(content=None, tool_calls=[_tool_call("probe_send", args)])
        first.choices[0].message.content = None
        run, _ = await _run(runner, _config("shadow"), [first, mock_litellm_response("Recorded.")])

        assert handlers.ran == [], "an outward tool ran in shadow"
        steps = [s for s in run.steps if s.tool_name == "probe_send"]
        assert len(steps) == 1
        step = steps[0]
        assert step.tool_input == args, "the recorded arguments must be complete"
        assert step.tool_output["shadow"] is True
        assert step.tool_output["executed"] is False
        assert not step.error_message

        from robothor.engine.run_verification import step_succeeded

        assert not step_succeeded(step), "a shadow call must never verify a claim"

    async def test_the_same_run_live_executes(self, runner, handlers, mock_litellm_response):
        args = {"to": "alice@example.com"}
        first = mock_litellm_response(content=None, tool_calls=[_tool_call("probe_send", args)])
        first.choices[0].message.content = None
        await _run(runner, _config("live"), [first, mock_litellm_response("Sent.")])
        assert handlers.ran == [("probe_send", args)]

    async def test_a_read_runs_in_shadow(self, runner, handlers, mock_litellm_response):
        first = mock_litellm_response(
            content=None, tool_calls=[_tool_call("probe_read", {"q": "a"})]
        )
        first.choices[0].message.content = None
        await _run(runner, _config("shadow"), [first, mock_litellm_response("Read.")])
        assert handlers.ran == [("probe_read", {"q": "a"})]

    async def test_the_operator_file_takes_effect_on_the_next_run(
        self, runner, handlers, mock_litellm_response, engine_config
    ):
        robothor_dir = Path(engine_config.workspace) / ".robothor"
        robothor_dir.mkdir(exist_ok=True)
        (robothor_dir / "config.yaml").write_text(f"{AGENT}:\n  mode: shadow\n")
        first = mock_litellm_response(
            content=None, tool_calls=[_tool_call("probe_send", {"to": "bob"})]
        )
        first.choices[0].message.content = None
        await _run(runner, _config("live"), [first, mock_litellm_response("ok")])
        assert handlers.ran == [], "the operator's shadow override was ignored"

    async def test_a_switch_to_shadow_holds_the_very_next_run_even_with_the_same_mtime(
        self, runner, handlers, mock_litellm_response, engine_config
    ):
        """Reproduced on a host bind mount: new content is visible at once while
        st_mtime lags, and two edits in one mtime tick look like none. The mode
        is the only stop, so the next run must see the new content."""
        cfg = Path(engine_config.workspace) / ".robothor" / "config.yaml"
        cfg.parent.mkdir(exist_ok=True)
        cfg.write_text(f"{AGENT}:\n  mode: live\n")
        stamp = cfg.stat()
        args = {"to": "bob"}

        def turn() -> list[Any]:
            first = mock_litellm_response(content=None, tool_calls=[_tool_call("probe_send", args)])
            first.choices[0].message.content = None
            return [first, mock_litellm_response("ok")]

        await _run(runner, _config("shadow"), turn())
        assert handlers.ran == [("probe_send", args)], "the operator's live entry was ignored"
        cfg.write_text(f"{AGENT}:\n  mode: shadow\n")
        os.utime(cfg, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        await _run(runner, _config("shadow"), turn())
        assert handlers.ran == [("probe_send", args)], "a run after the switch to shadow ran live"

    async def test_the_mode_is_read_once_per_run(self, runner, mock_litellm_response, monkeypatch):
        reads: list[Any] = []
        real = agent_mode._read_operator_file

        def counting(workspace: Any) -> Any:
            reads.append(workspace)
            return real(workspace)

        monkeypatch.setattr(agent_mode, "_read_operator_file", counting)
        await _run(runner, _config("shadow"), [mock_litellm_response("done")])
        assert len(reads) == 1

    async def test_an_off_agent_does_not_run_and_says_so(self, runner, mock_litellm_response):
        run, llm = await _run(runner, _config("off"), [mock_litellm_response("should not run")])
        assert llm.await_count == 0
        assert run.status == RunStatus.SKIPPED
        assert "Not run" in (run.error_message or "")
        assert "off" in (run.error_message or "")

    async def test_the_parent_mode_comes_back_after_a_nested_run(
        self, runner, mock_litellm_response
    ):
        with agent_mode.mode_scope(agent_mode.LIVE):
            await _run(runner, _config("shadow"), [mock_litellm_response("done")])
            assert agent_mode.current_mode() == agent_mode.LIVE


async def test_a_workflow_step_naming_an_off_agent_reports_it_plainly(
    engine_config, monkeypatch: pytest.MonkeyPatch
):
    from robothor.engine import dedup, delivery
    from robothor.engine.models import WorkflowStepStatus
    from robothor.engine.workflow import WorkflowEngine, WorkflowStepDef, WorkflowStepResult

    (Path(engine_config.manifest_dir) / f"{AGENT}.yaml").write_text(
        f"id: {AGENT}\nname: Test\ndescription: t\nmode: off\n"
    )
    monkeypatch.setattr(delivery, "deliver", AsyncMock())
    monkeypatch.setattr(dedup, "try_acquire", AsyncMock(return_value=True))
    monkeypatch.setattr(dedup, "release", AsyncMock())
    with patch("robothor.engine.runner.get_registry"):
        runner = AgentRunner(engine_config)
    engine = WorkflowEngine(engine_config, runner)
    run = MagicMock()
    run.context = {}
    run.tenant_id = "test-tenant"
    run.user_id = ""
    run.user_role = ""
    run.correlation_id = "c"
    result = WorkflowStepResult(step_id="s1")
    llm = AsyncMock()
    with patch("litellm.acompletion", llm):
        await engine._run_agent_step(
            WorkflowStepDef(id="s1", agent_id=AGENT, message="go"), run, result
        )
    assert llm.await_count == 0
    assert result.status != WorkflowStepStatus.COMPLETED
    assert "Not run" in (result.error_message or "")


async def test_an_off_run_is_not_announced(monkeypatch: pytest.MonkeyPatch):
    """Switching an agent off must make it quiet, not post "Task incomplete"
    to its delivery target on every trigger."""
    from robothor.engine import delivery
    from robothor.engine.models import TriggerType

    sender = AsyncMock(return_value=[object()])
    delivery.set_telegram_sender(sender)
    monkeypatch.setattr(delivery, "_persist_delivery_status", AsyncMock())
    try:
        cfg = _config("off")
        cfg.delivery_mode = DeliveryMode.ANNOUNCE
        cfg.delivery_to = "12345"
        run = agent_mode.not_run(AGENT, "go", TriggerType.CRON, None, "test-tenant")
        await delivery.deliver(cfg, run)
    finally:
        delivery.set_telegram_sender(None)  # type: ignore[arg-type]
    sender.assert_not_called()
    assert run.delivery_status == agent_mode.OFF_DELIVERY_STATUS
    assert not run.output_text


async def test_an_off_heartbeat_sends_no_status_ping(monkeypatch: pytest.MonkeyPatch):
    from robothor.engine import delivery, scheduler
    from robothor.engine.models import TriggerType

    sender = AsyncMock()
    monkeypatch.setattr(delivery, "get_platform_sender", lambda name: sender)
    cfg = _config("off")
    cfg.delivery_to = "12345"
    run = agent_mode.not_run(AGENT, "go", TriggerType.CRON, None, "test-tenant")
    await scheduler._maybe_emit_heartbeat_status_ping(cfg, run, "hb")
    sender.assert_not_called()


# ─── outward tools named before they are registered ──────────────────


class TestPendingOutwardTools:
    """A core tool still on its way (another branch) can be classified now.

    It lives in ``PENDING_OUTWARD_NAMES``, not ``OUTWARD_TOOLS``, so the
    "only registered tools" assertion keeps its meaning; once registered it
    must move across, which the drift test below enforces.
    """

    def test_escalating_a_case_is_outward(self):
        from robothor.engine.tools.constants import OUTWARD_TOOLS

        assert "escalate_case" in OUTWARD_TOOLS

    def test_a_pending_name_is_unregistered_or_already_moved(self):
        from robothor.engine.tools.constants import OUTWARD_TOOLS, PENDING_OUTWARD_NAMES
        from robothor.engine.tools.dispatch import builtin_handlers

        registered = set(builtin_handlers())
        stale = {n for n in PENDING_OUTWARD_NAMES if n in registered and n not in OUTWARD_TOOLS}
        assert not stale, f"registered now: move {sorted(stale)} into OUTWARD_TOOLS"

    def test_a_pending_name_is_never_read_only(self):
        from robothor.engine.tools.constants import PENDING_OUTWARD_NAMES, READONLY_TOOLS

        assert not PENDING_OUTWARD_NAMES & READONLY_TOOLS

    async def test_an_unregistered_pending_name_is_harmless(self, handlers, monkeypatch):
        """Named but not registered: the call is an unknown tool, in shadow as
        in live, never a shadow record of a tool that does not exist."""
        monkeypatch.setattr(outward, "PENDING_OUTWARD_NAMES", frozenset({"example_pending"}))
        for mode in (agent_mode.SHADOW, agent_mode.LIVE):
            with agent_mode.mode_scope(mode):
                result = await _call("example_pending", {"reason": "x"})
            assert "Unknown tool" in str(result.get("error")), (mode, result)
            assert not result.get("shadow")

    async def test_once_registered_it_is_held_in_shadow(self, handlers, monkeypatch):
        from robothor.engine.tools import dispatch

        ran: list[str] = []

        async def escalate(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
            ran.append("escalate_case")
            return {"task_id": "t1"}

        table = {**handlers.table(), "escalate_case": escalate}
        monkeypatch.setattr(dispatch, "_get_handlers", lambda: table)
        with agent_mode.mode_scope(agent_mode.SHADOW):
            result = await _call("escalate_case", {"reason": "x"})
        assert ran == []
        assert result["shadow"] is True
        with agent_mode.mode_scope(agent_mode.LIVE):
            await _call("escalate_case", {"reason": "x"})
        assert ran == ["escalate_case"]


def test_the_shell_rule_is_linear_on_hostile_input():
    """The recognizer reads text the model wrote; a pathological input must
    not stall the event loop (a polynomial regular expression would)."""
    import time

    hostile = "\n" * 50_000 + "git" + " a" * 50_000
    started = time.monotonic()
    outward.is_outward("exec", {"command": hostile})
    outward.is_outward("execute_code", {"code": "[" + "'" * 50_000})
    assert time.monotonic() - started < 2.0
