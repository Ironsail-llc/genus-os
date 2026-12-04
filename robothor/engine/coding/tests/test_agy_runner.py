"""The `agy` (Antigravity CLI) backend: argv, stream-json parser, sandbox, env, and job routing."""

from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from robothor.engine.coding.agy_runner import (
    AgyStreamParser,
    build_agy_argv,
    resolve_agy_model_and_effort,
    run_agy,
)
from robothor.engine.coding.codex_runner import BACKENDS, resolve_backend
from robothor.engine.coding.env import agy_host_login_present, build_agy_env
from robothor.engine.coding.jobs import (
    REVIEW_SYSTEM_PROMPT,
    Acceptance,
    CodingJobManager,
    JobStatus,
    MemoryJobStore,
)
from robothor.engine.coding.runner import ClaudeInvocation, ClaudeResult, ProgressEvent
from robothor.engine.coding.sandbox import JobPaths, build_agy_settings, secret_paths

HOME = Path("/users/alice")
WS = Path("/srv/genus")
TENANT = "test-tenant"
SESSION = "5f0c7a52-0000-4000-8000-0000000000bb"


def _inv(tmp_path: Path, **kw: Any) -> ClaudeInvocation:
    return ClaudeInvocation(prompt="review it", cwd=tmp_path, binary="/usr/bin/agy", **kw)


def _paths(tmp_path: Path, **kw: Any) -> JobPaths:
    common = tmp_path / "repo" / ".git"
    for sub in ("objects", "refs/heads/genus", "logs/refs/heads/genus", "hooks", "worktrees/j1"):
        (common / sub).mkdir(parents=True, exist_ok=True)
    (common / "config").write_text("")
    base: dict[str, Any] = {
        "home": HOME,
        "workspace": WS,
        "worktree": tmp_path / "wt" / "j1",
        "git_common_dir": common,
        "git_admin_dir": common / "worktrees" / "j1",
        "branch": None,
    }
    base.update(kw)
    return JobPaths(**base)


# ── backend & model resolution ────────────────────────────────────────


def test_agy_is_a_supported_backend():
    assert set(BACKENDS) == {"claude_code", "codex", "agy"}


def test_resolve_backend_explicit_and_model_auto_detect(monkeypatch):
    monkeypatch.delenv("ROBOTHOR_CODING_BACKEND", raising=False)
    assert resolve_backend(backend="agy", model="opus") == "agy"
    # `claude` is accepted as the short name of `claude_code`.
    assert resolve_backend(backend="claude", model="gemini-4-neon-high") == "claude_code"
    assert resolve_backend(backend="claude_code", model="gemini-4-neon-high") == "claude_code"
    assert resolve_backend(backend="", model="gemini-4-neon-high") == "agy"
    assert resolve_backend(backend=None, model="gemini-4-neon") == "agy"
    assert resolve_backend(model="Gemini-4-neon") == "agy"
    assert resolve_backend(backend=None, model="opus") == "claude_code"
    with pytest.raises(ValueError, match="backend"):
        resolve_backend(backend="unknown-cli")


def test_resolve_backend_precedence_against_the_configured_backend(monkeypatch):
    from robothor.settings import reset_settings

    monkeypatch.setenv("ROBOTHOR_CODING_BACKEND", "agy")
    reset_settings()
    assert resolve_backend() == "agy"
    assert resolve_backend(model="opus") == "agy"
    # A model prefix names its CLI whatever the instance default is.
    assert resolve_backend(model="codex/gpt-6.2-astra") == "codex"
    # The explicit per-job backend beats everything.
    assert resolve_backend(backend="claude", model="gemini-4-neon") == "claude_code"

    monkeypatch.setenv("ROBOTHOR_CODING_BACKEND", "codex")
    reset_settings()
    assert resolve_backend(model="gemini-4-neon-high") == "agy"
    assert resolve_backend(model="gpt-6.2-astra") == "codex"

    monkeypatch.setenv("ROBOTHOR_CODING_BACKEND", "claude")
    reset_settings()
    assert resolve_backend() == "claude_code"


def test_resolve_agy_model_and_effort_avoids_suffix_conflict():
    # Matching suffix stays as-is so init.model reports the exact slug.
    assert resolve_agy_model_and_effort("gemini-4-neon-high", "high") == (
        "gemini-4-neon-high",
        "high",
    )
    assert resolve_agy_model_and_effort("gemini-4-neon-high", None) == (
        "gemini-4-neon-high",
        None,
    )
    # Deep review raises effort to xhigh: strip conflicting -high suffix so agy accepts it.
    assert resolve_agy_model_and_effort("gemini-4-neon-high", "xhigh") == (
        "gemini-4-neon",
        "xhigh",
    )
    assert resolve_agy_model_and_effort("gemini-4-neon", "xhigh") == (
        "gemini-4-neon",
        "xhigh",
    )


# ── argv ──────────────────────────────────────────────────────────────


def test_agy_argv_uses_stream_json_and_never_puts_prompt_in_argv(tmp_path):
    schema = {"type": "object", "properties": {"verdict": {"type": "string"}}}
    settings = {"enableTerminalSandbox": True}
    argv = build_agy_argv(
        _inv(
            tmp_path,
            model="gemini-4-neon-high",
            effort="high",
            json_schema=schema,
            settings=settings,
            resume_session_id=SESSION,
        ),
        sandbox_enabled=True,
    )

    assert argv[0] == "/usr/bin/agy"
    assert argv[argv.index("--input-format") + 1] == "stream-json"
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert "--disable-slash-commands" in argv
    assert "--sandbox" in argv
    assert argv[argv.index("--model") + 1] == "gemini-4-neon-high"
    assert argv[argv.index("--effort") + 1] == "high"
    assert json.loads(argv[argv.index("--json-schema") + 1]) == schema
    assert json.loads(argv[argv.index("--settings") + 1]) == settings
    assert argv[argv.index("--conversation") + 1] == SESSION
    assert "review it" not in argv


def test_agy_argv_refuses_bad_session_id(tmp_path):
    with pytest.raises(ValueError, match="session"):
        build_agy_argv(_inv(tmp_path, resume_session_id="--dangerously-skip-permissions"))


# ── stream parser ─────────────────────────────────────────────────────


def test_agy_stream_parser_reads_init_tools_and_structured_result():
    parser = AgyStreamParser()
    lines = [
        json.dumps(
            {
                "event": "init",
                "conversation_id": SESSION,
                "init": {"model": "gemini-4-neon-high", "cwd": "/tmp/wt"},
            }
        ),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": SESSION,
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "git diff origin/main...HEAD"},
                    },
                },
            }
        ),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": SESSION,
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "git diff origin/main...HEAD"},
                        "output": "diff --git a/x.py b/x.py",
                    },
                },
            }
        ),
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": SESSION,
                    "status": "SUCCESS",
                    "response": '{"verdict":"APPROVE","summary":"Clean","issues":[],"prior_issues":[]}',
                    "duration_seconds": 6.2,
                    "num_turns": 1,
                    "structured_output": {
                        "verdict": "APPROVE",
                        "summary": "Clean",
                        "issues": [],
                        "prior_issues": [],
                    },
                },
            }
        ),
    ]
    events: list[ProgressEvent] = []
    for line in lines:
        events.extend(parser.feed(line))
    result = parser.finish(exit_code=0, stderr_tail="", timed_out=False)

    assert result.is_error is False
    assert result.session_id == SESSION
    assert result.model == "gemini-4-neon-high"
    assert result.models_used == ["gemini-4-neon-high"]
    assert result.structured_output == {
        "verdict": "APPROVE",
        "summary": "Clean",
        "issues": [],
        "prior_issues": [],
    }
    assert result.num_turns == 1
    assert any(e.kind == "init" for e in events)
    assert any(e.kind == "tool_use" and "git diff" in e.summary for e in events)
    assert any(e.kind == "tool_result" and e.summary.startswith("ok:") for e in events)


def test_agy_stream_parser_reports_error_on_error_status_or_denied_empty_turn():
    parser = AgyStreamParser()
    parser.feed(
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": SESSION,
                    "status": "ERROR",
                    "response": "",
                    "error": "invalid model selection",
                    "num_turns": 0,
                },
            }
        )
    )
    res = parser.finish(exit_code=1, stderr_tail="", timed_out=False)
    assert res.is_error is True
    assert "invalid model selection" in res.error_summary

    parser2 = AgyStreamParser()
    parser2.feed(
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": SESSION,
                    "status": "SUCCESS",
                    "response": "",
                    "num_turns": 1,
                    "denied_actions": [{"action": "command", "display_name": "Bash"}],
                },
            }
        )
    )
    res2 = parser2.finish(exit_code=0, stderr_tail="", timed_out=False)
    assert res2.is_error is True
    assert len(res2.permission_denials) == 1


# ── subprocess ────────────────────────────────────────────────────────


def _fake_agy(tmp_path: Path, body: str) -> str:
    script = tmp_path / "fake-agy"
    script.write_text(f"#!{sys.executable}\n" + textwrap.dedent(body))
    script.chmod(0o755)
    return str(script)


async def test_run_agy_sends_stream_json_user_message_over_stdin(tmp_path):
    binary = _fake_agy(
        tmp_path,
        f"""
        import sys, json, pathlib
        raw = sys.stdin.read()
        pathlib.Path("stdin.txt").write_text(raw)
        pathlib.Path("argv.txt").write_text("\\n".join(sys.argv[1:]))
        print(json.dumps({{"event": "init", "conversation_id": {SESSION!r}, "init": {{"model": "gemini-4-neon-high"}}}}), flush=True)
        print(json.dumps({{"event": "result", "result": {{"conversation_id": {SESSION!r}, "status": "SUCCESS", "response": "ok", "num_turns": 1, "structured_output": {{"verdict": "APPROVE"}}}}}}), flush=True)
        """,
    )
    seen: list[ProgressEvent] = []
    inv = ClaudeInvocation(
        prompt="check this diff",
        cwd=tmp_path,
        binary=binary,
        model="gemini-4-neon-high",
        effort="high",
        append_system_prompt="be concise",
    )

    result = await run_agy(inv, env={"PATH": "/usr/bin:/bin"}, timeout_s=30, on_event=seen.append)

    assert result.is_error is False
    assert result.session_id == SESSION
    assert result.model == "gemini-4-neon-high"
    assert result.structured_output == {"verdict": "APPROVE"}
    msg = json.loads((tmp_path / "stdin.txt").read_text().strip())
    assert msg["event"] == "user"
    assert "be concise" in msg["message"]["content"]
    assert "check this diff" in msg["message"]["content"]
    assert "check this diff" not in (tmp_path / "argv.txt").read_text()


# ── sandbox & env ─────────────────────────────────────────────────────


def test_secret_paths_include_gemini_dir():
    assert str(HOME / ".gemini") in set(secret_paths(HOME, WS))


def test_agy_review_settings_sandbox_is_read_only_and_denies_secrets(tmp_path):
    paths = _paths(tmp_path)
    cfg = build_agy_settings("review", paths, allowed_domains=("pypi.org",), sandbox_enabled=True)

    assert cfg["enableTerminalSandbox"] is True
    assert cfg["toolPermission"] == "proceed-in-sandbox"
    assert cfg["allowNonWorkspaceAccess"] is False
    allow = cfg["permissions"]["allow"]
    deny = cfg["permissions"]["deny"]
    assert f"read_file({paths.git_common_dir})" in allow
    assert "write_file(*)" in deny
    assert f"read_file({HOME / '.ssh'})" in deny
    assert f"read_file({HOME / '.gemini'})" in deny
    assert f"read_file({WS / 'brain'})" in deny
    assert "command(git push)" in deny
    assert "command(gh)" in deny
    assert "read_url(*)" in deny
    assert "mcp(*)" in deny


def test_agy_env_strips_engine_secrets_and_keeps_real_home(tmp_path):
    base = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "LANG": "C.UTF-8",
        "ANTHROPIC_API_KEY": "sk-ant-secret",
        "DATABASE_URL": "postgresql://user:pass@host/db",
    }
    env = build_agy_env(job_id="job-1", base=base, git_identity=("Alice", "alice@example.com"))
    assert env["HOME"] == str(tmp_path)
    assert "ANTHROPIC_API_KEY" not in env
    assert "DATABASE_URL" not in env
    assert env["GIT_AUTHOR_NAME"] == "Alice"
    assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_agy_host_login_present_checks_oauth_token_file(tmp_path):
    assert agy_host_login_present({"HOME": str(tmp_path)}) is False
    tok = tmp_path / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    tok.parent.mkdir(parents=True)
    tok.write_text("oauth")
    assert agy_host_login_present({"HOME": str(tmp_path)}) is True


# ── CodingJobManager routing ──────────────────────────────────────────

_REVIEW_OUT = {"verdict": "APPROVE", "summary": "Looks good", "issues": [], "prior_issues": []}


def _agy_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tok = tmp_path / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    tok.parent.mkdir(parents=True)
    tok.write_text("oauth")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


class _Calls:
    """Fake claude / codex / agy runners that record which one each round reached."""

    def __init__(self, agy_result: ClaudeResult | None = None) -> None:
        self.claude: list[ClaudeInvocation] = []
        self.codex: list[Any] = []
        self.agy: list[tuple[ClaudeInvocation, dict[str, str], bool]] = []
        self.agy_result = agy_result or ClaudeResult(
            session_id=SESSION,
            is_error=False,
            subtype="success",
            result_text="ok",
            total_cost_usd=0.0,
            num_turns=1,
            structured_output=_REVIEW_OUT,
            model="gemini-4-neon-high",
            models_used=["gemini-4-neon-high"],
        )

    async def claude_runner(self, inv, *, env, timeout_s, on_event=None):
        self.claude.append(inv)
        return ClaudeResult(SESSION, False, "success", "claude", 0.0, 1)

    async def codex_runner(self, inv, *, env, timeout_s, on_event=None):
        self.codex.append(inv)
        return ClaudeResult(SESSION, False, "success", "codex", 0.0, 1)

    async def agy_runner(self, inv, *, env, timeout_s, on_event=None, sandbox_enabled=True):
        self.agy.append((inv, env, sandbox_enabled))
        return self.agy_result

    def manager(self) -> CodingJobManager:
        return CodingJobManager(
            store=MemoryJobStore(),
            runner=self.claude_runner,
            codex_runner=self.codex_runner,
            agy_runner=self.agy_runner,
            token_resolver=lambda tenant: None,
        )


async def _review(mgr: CodingJobManager, repo: Path, **kw: Any):
    job = await mgr.start(
        tenant_id=TENANT,
        agent_id="pr-reviewer",
        task="review this PR",
        repo_path=str(repo),
        acceptance=Acceptance(require_commit=False),
        mode="review",
        json_schema={"type": "object"},
        **kw,
    )
    return await mgr.wait(job.id, TENANT, timeout_s=20)


async def test_manager_routes_agy_review_job_to_agy_runner(
    git_repo, coding_env, monkeypatch, tmp_path
):
    _agy_login(tmp_path, monkeypatch)
    calls = _Calls()

    job = await _review(
        calls.manager(), git_repo, model="gemini-4-neon-high", effort="high", backend="agy"
    )

    assert job.status == JobStatus.DONE, job.error
    assert len(calls.claude) == 0
    assert len(calls.codex) == 0
    assert len(calls.agy) == 1
    inv, env, sandbox_enabled = calls.agy[0]
    assert inv.model == "gemini-4-neon-high"
    assert inv.settings is not None
    assert inv.settings["enableTerminalSandbox"] is True
    assert sandbox_enabled is True
    assert "write_file(*)" in inv.settings["permissions"]["deny"]
    assert inv.append_system_prompt == REVIEW_SYSTEM_PROMPT
    assert env["HOME"] == str(tmp_path)
    assert job.result["model"] == "gemini-4-neon-high"
    assert job.result["backend"] == "agy"
    assert job.result["structured_output"]["verdict"] == "APPROVE"


async def test_manager_selects_agy_for_a_gemini_model_without_a_backend(
    git_repo, coding_env, monkeypatch, tmp_path
):
    _agy_login(tmp_path, monkeypatch)
    monkeypatch.delenv("ROBOTHOR_CODING_BACKEND", raising=False)
    calls = _Calls()

    job = await _review(calls.manager(), git_repo, model="gemini-4-neon-high")

    assert job.status == JobStatus.DONE, job.error
    assert job.result["backend"] == "agy"
    assert len(calls.agy) == 1 and not calls.claude and not calls.codex


async def test_manager_explicit_claude_backend_keeps_the_claude_runner(
    git_repo, coding_env, monkeypatch, tmp_path
):
    monkeypatch.setenv("ROBOTHOR_CODING_BACKEND", "agy")
    calls = _Calls()

    job = await _review(calls.manager(), git_repo, model="opus", backend="claude")

    assert job.result["backend"] == "claude_code"
    assert calls.claude and not calls.agy and not calls.codex


async def test_manager_rejects_an_unknown_backend(git_repo, coding_env):
    with pytest.raises(ValueError, match="backend"):
        await _review(_Calls().manager(), git_repo, backend="unknown-cli")


async def test_agy_job_fails_clearly_without_an_agy_login(
    git_repo, coding_env, monkeypatch, tmp_path
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    calls = _Calls()

    job = await _review(calls.manager(), git_repo, model="gemini-4-neon-high", backend="agy")

    assert job.status == JobStatus.FAILED
    assert "Antigravity CLI credential" in (job.error or "")
    assert not calls.agy


async def test_agy_error_without_a_session_is_labelled_agy(
    git_repo, coding_env, monkeypatch, tmp_path
):
    _agy_login(tmp_path, monkeypatch)
    calls = _Calls(
        ClaudeResult(
            session_id=None,
            is_error=True,
            subtype="error",
            result_text="invalid model selection",
            total_cost_usd=0.0,
            num_turns=0,
        )
    )

    job = await _review(calls.manager(), git_repo, model="gemini-4-neon-high", backend="agy")

    assert job.status == JobStatus.FAILED
    assert (job.error or "").startswith("agy failed:")


async def test_a_killed_agy_round_is_not_charged_the_whole_remaining_budget(
    git_repo, coding_env, monkeypatch, tmp_path
):
    # agy reports no cost, like codex: a round that dies before its result
    # must not drain the budget and fail the job's next round as "exhausted".
    _agy_login(tmp_path, monkeypatch)
    calls = _Calls(
        ClaudeResult(
            session_id=SESSION,
            is_error=True,
            subtype="no_result",
            result_text="",
            total_cost_usd=0.0,
            num_turns=0,
            timed_out=True,
            got_result=False,
        )
    )

    job = await _review(
        calls.manager(), git_repo, model="gemini-4-neon-high", backend="agy", max_budget_usd=5.0
    )

    assert job.cost_usd == 0.0
    assert "budget" not in (job.error or "")
