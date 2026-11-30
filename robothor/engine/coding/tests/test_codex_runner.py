"""Codex CLI coding driver: argv, JSONL stream parser, env isolation, and job routing."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from robothor.engine.coding import env as coding_env
from robothor.engine.coding import sandbox
from robothor.engine.coding.codex_runner import (
    CodexInvocation,
    CodexStreamParser,
    build_codex_argv,
    resolve_backend,
    run_codex,
    strip_codex_prefix,
)
from robothor.engine.coding.jobs import (
    Acceptance,
    CodingJobManager,
    JobStatus,
    MemoryJobStore,
)
from robothor.engine.coding.runner import ClaudeResult, ProgressEvent

THREAD_ID = "01a22e95-4da9-7422-a453-f1e0c638bc98"
TENANT = "test-tenant"

FLEET_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "TERM": "xterm",
    "TZ": "UTC",
    "HOME": "/users/alice",
    "OPENAI_API_KEY": "sk-proj-" + "x" * 40,
    "OPENAI_BASE_URL": "https://api.openai.com/v1",
    "OPENAI_ORG_ID": "org-123",
    "OPENAI_PROJECT": "proj-123",
    "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-" + "z" * 40,
    "ANTHROPIC_API_KEY": "sk-ant-" + "c" * 40,
    "DATABASE_URL": "postgresql://alice:hunter2@db/genus",
    "GITHUB_TOKEN": "ghp_" + "d" * 36,
    "XDG_CONFIG_HOME": "/users/alice/.config",
}


# ── Backend selection ────────────────────────────────────────────────


def test_resolve_backend_defaults_to_claude_code(monkeypatch):
    monkeypatch.delenv("ROBOTHOR_CODING_BACKEND", raising=False)
    assert resolve_backend() == "claude_code"
    assert resolve_backend(model="opus") == "claude_code"


def test_resolve_backend_uses_codex_for_env_or_model_prefix(monkeypatch):
    monkeypatch.delenv("ROBOTHOR_CODING_BACKEND", raising=False)
    assert resolve_backend(model="codex/gpt-6.2-astra") == "codex"
    assert strip_codex_prefix("codex/gpt-6.2-astra") == "gpt-6.2-astra"
    assert strip_codex_prefix("gpt-6.2-astra") == "gpt-6.2-astra"

    monkeypatch.setenv("ROBOTHOR_CODING_BACKEND", "codex")
    assert resolve_backend(model="gpt-6.2-astra") == "codex"
    assert resolve_backend() == "codex"


def test_resolve_backend_rejects_unknown_value(monkeypatch):
    monkeypatch.setenv("ROBOTHOR_CODING_BACKEND", "unknown-runner")
    with pytest.raises(ValueError, match="backend"):
        resolve_backend()


# ── Environment isolation & subscription auth ────────────────────────


def test_build_codex_env_strips_api_keys_and_uses_codex_home(tmp_path, monkeypatch):
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    monkeypatch.setenv("ROBOTHOR_CODEX_HOME", str(codex_home))
    monkeypatch.setenv("ROBOTHOR_CODING_WORKSPACE", str(tmp_path / "coding"))

    env = coding_env.build_codex_env(
        job_id="job-1",
        base=FLEET_ENV,
        git_identity=("Alice Example", "agent@example.com"),
    )

    for forbidden in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_ORG_ID",
        "OPENAI_PROJECT",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "ANTHROPIC_API_KEY",
        "DATABASE_URL",
        "GITHUB_TOKEN",
        "GH_TOKEN",
    ):
        assert forbidden not in env, forbidden

    assert env["CODEX_HOME"] == str(codex_home)
    expected_home = tmp_path / "coding" / ".home" / "job-1"
    assert env["HOME"] == str(expected_home)
    assert env["XDG_CONFIG_HOME"] == str(expected_home / ".config")
    assert expected_home.is_dir()
    assert oct(expected_home.stat().st_mode & 0o777) == "0o700"
    assert env["GIT_AUTHOR_NAME"] == "Alice Example"
    assert env["GIT_COMMITTER_EMAIL"] == "agent@example.com"


def test_codex_login_present_checks_auth_json(tmp_path, monkeypatch):
    codex_home = tmp_path / "codex"
    codex_home.mkdir()
    monkeypatch.setenv("ROBOTHOR_CODEX_HOME", str(codex_home))

    assert coding_env.codex_login_present() is False
    (codex_home / "auth.json").write_text('{"tokens": {}}', encoding="utf-8")
    assert coding_env.codex_login_present() is True


def test_sandbox_secret_paths_includes_codex_home(tmp_path, monkeypatch):
    codex_home = tmp_path / "custom-codex"
    codex_home.mkdir()
    monkeypatch.setenv("ROBOTHOR_CODEX_HOME", str(codex_home))
    paths = sandbox.JobPaths(
        home=tmp_path / "home",
        workspace=tmp_path / "workspace",
        worktree=tmp_path / "wt",
    )
    secrets = sandbox.secret_paths(paths.home, paths.workspace, keep=(paths.worktree,))
    assert str(codex_home) in secrets
    assert str(tmp_path / "home" / ".codex") in secrets


# ── argv construction ────────────────────────────────────────────────


def test_build_codex_argv_for_review_and_deep_effort(tmp_path):
    schema_path = tmp_path / "schema.json"
    last_msg = tmp_path / "last.json"
    inv = CodexInvocation(
        prompt="review this PR",
        cwd=tmp_path / "wt",
        binary="/opt/codex/bin/codex",
        model="codex/gpt-6.2-astra",
        effort="high",
        mode="review",
        sandbox_required=True,
        allowed_domains=("pypi.org",),  # must be ignored in review mode
        denied_read_paths=("/etc/genus", "/workspace/coding/.codex"),
        writable_paths=(str(tmp_path / "wt"),),  # must be ignored in review mode
    )
    argv = build_codex_argv(inv, schema_path=schema_path, last_message_path=last_msg)

    assert argv[:2] == ["/opt/codex/bin/codex", "exec"]
    assert "--json" in argv
    assert "--ignore-user-config" in argv
    assert "--ignore-rules" in argv
    assert 'default_permissions="genus_job"' in argv
    fs_arg = next(a for a in argv if a.startswith("permissions.genus_job.filesystem="))
    assert '"/" = "read"' in fs_arg
    assert '"/etc/genus" = "none"' in fs_arg
    assert '"/workspace/coding/.codex" = "none"' in fs_arg
    assert '"write"' not in fs_arg
    assert "permissions.genus_job.network.enabled=false" in argv
    assert argv[argv.index("--cd") + 1] == str(tmp_path / "wt")
    assert argv[argv.index("--model") + 1] == "gpt-6.2-astra"
    assert 'model_reasoning_effort="high"' in argv
    assert 'approval_policy="never"' in argv
    assert 'web_search="disabled"' in argv
    assert argv[argv.index("--output-schema") + 1] == str(schema_path)
    assert argv[argv.index("--output-last-message") + 1] == str(last_msg)
    assert argv[-1] == "-"


def test_build_codex_argv_for_resume_and_validates_session_id(tmp_path):
    last_msg = tmp_path / "last.json"
    inv = CodexInvocation(
        prompt="second pass",
        cwd=tmp_path / "wt",
        binary="/opt/codex/bin/codex",
        model="gpt-6.2-astra",
        effort="xhigh",
        mode="review",
        denied_read_paths=("/etc/genus",),
        resume_session_id=THREAD_ID,
    )
    argv = build_codex_argv(inv, schema_path=None, last_message_path=last_msg)

    assert argv[:3] == ["/opt/codex/bin/codex", "exec", "resume"]
    assert "--cd" not in argv
    assert 'default_permissions="genus_job"' in argv
    assert any('"/etc/genus" = "none"' in a for a in argv)
    assert "permissions.genus_job.network.enabled=false" in argv
    assert 'model_reasoning_effort="xhigh"' in argv
    assert argv[-2:] == [THREAD_ID, "-"]

    bad = CodexInvocation(
        prompt="hi",
        cwd=tmp_path,
        binary="/opt/codex/bin/codex",
        resume_session_id="--dangerously-bypass-approvals-and-sandbox",
    )
    with pytest.raises(ValueError, match="session id"):
        build_codex_argv(bad, schema_path=None, last_message_path=last_msg)


def test_build_codex_argv_rejects_unknown_effort(tmp_path):
    inv = CodexInvocation(
        prompt="hi",
        cwd=tmp_path,
        binary="/opt/codex/bin/codex",
        effort="turbo",
    )
    with pytest.raises(ValueError, match="effort"):
        build_codex_argv(inv, schema_path=None, last_message_path=tmp_path / "last.json")


# ── Stream parser ────────────────────────────────────────────────────


def test_codex_stream_parser_tracks_thread_commands_and_structured_output():
    parser = CodexStreamParser(model="codex/gpt-6.2-astra", expect_json=True)
    events: list[ProgressEvent] = []
    lines = [
        json.dumps({"type": "thread.started", "thread_id": THREAD_ID}),
        json.dumps({"type": "turn.started"}),
        json.dumps(
            {
                "type": "item.started",
                "item": {
                    "id": "item_1",
                    "type": "command_execution",
                    "command": "git diff origin/main...HEAD",
                    "status": "in_progress",
                },
            }
        ),
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "id": "item_2",
                    "type": "agent_message",
                    "text": json.dumps(
                        {"verdict": "APPROVE", "summary": "ok", "issues": [], "prior_issues": []}
                    ),
                },
            }
        ),
        json.dumps(
            {
                "type": "turn.completed",
                "usage": {"input_tokens": 1200, "output_tokens": 42},
            }
        ),
    ]
    for line in lines:
        events.extend(parser.feed(line))

    result = parser.finish(exit_code=0, stderr_tail="", timed_out=False, last_message_text=None)
    assert result.session_id == THREAD_ID
    assert result.is_error is False
    assert result.got_result is True
    assert result.model == "gpt-6.2-astra"
    assert result.models_used == ["gpt-6.2-astra"]
    assert result.num_turns == 1
    assert result.usage == {"input_tokens": 1200, "output_tokens": 42}
    assert result.structured_output == {
        "verdict": "APPROVE",
        "summary": "ok",
        "issues": [],
        "prior_issues": [],
    }
    assert any(e.kind == "init" and e.session_id == THREAD_ID for e in events)
    assert any(e.kind == "tool_use" and "git diff" in e.summary for e in events)


def test_codex_stream_parser_marks_turn_failed_as_error():
    parser = CodexStreamParser(model="gpt-6.2-astra", expect_json=True)
    parser.feed(json.dumps({"type": "thread.started", "thread_id": THREAD_ID}))
    parser.feed(json.dumps({"type": "turn.failed", "error": {"message": "rate limit"}}))
    result = parser.finish(exit_code=1, stderr_tail="", timed_out=False, last_message_text=None)
    assert result.is_error is True
    assert "rate limit" in result.error_summary


# ── Subprocess execution ─────────────────────────────────────────────


async def test_run_codex_executes_subprocess_and_cleans_up_temp_files(tmp_path):
    fake_bin = tmp_path / "fake-codex"
    recorded = tmp_path / "recorded.json"
    fake_bin.write_text(
        f"""#!{sys.executable}
import json, pathlib, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
schema_idx = argv.index("--output-schema")
schema_path = pathlib.Path(argv[schema_idx + 1])
out_idx = argv.index("--output-last-message")
out_path = pathlib.Path(argv[out_idx + 1])
pathlib.Path({str(recorded)!r}).write_text(json.dumps({{
    "argv": argv,
    "prompt": prompt,
    "schema": json.loads(schema_path.read_text()),
    "schema_path": str(schema_path),
}}))
payload = json.dumps({{"verdict": "APPROVE", "summary": "clean", "issues": [], "prior_issues": []}})
out_path.write_text(payload)
print(json.dumps({{"type": "thread.started", "thread_id": {THREAD_ID!r}}}))
print(json.dumps({{"type": "turn.started"}}))
print(json.dumps({{"type": "item.completed", "item": {{"id": "i1", "type": "agent_message", "text": payload}}}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 10, "output_tokens": 5}}}}))
""",
        encoding="utf-8",
    )
    fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)

    schema = {"type": "object", "properties": {"verdict": {"type": "string"}}}
    seen: list[ProgressEvent] = []
    res = await run_codex(
        CodexInvocation(
            prompt="review diff",
            cwd=tmp_path,
            binary=str(fake_bin),
            model="gpt-6.2-astra",
            effort="high",
            mode="review",
            json_schema=schema,
            system_prompt="Headless review worker.",
        ),
        env={"PATH": "/usr/bin:/bin"},
        timeout_s=10.0,
        on_event=seen.append,
    )

    assert res.is_error is False
    assert res.session_id == THREAD_ID
    assert res.model == "gpt-6.2-astra"
    assert res.structured_output["verdict"] == "APPROVE"
    meta = json.loads(recorded.read_text())
    assert "review diff" in meta["prompt"]
    assert "Headless review worker." in meta["prompt"]
    assert meta["schema"] == schema
    # Temp schema file cleaned up after run
    assert not Path(meta["schema_path"]).exists()


# ── CodingJobManager routing ─────────────────────────────────────────


async def test_job_manager_routes_codex_review_job_and_fails_without_auth(
    git_repo, coding_env, tmp_path, monkeypatch
):
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    monkeypatch.setenv("ROBOTHOR_CODEX_HOME", str(codex_home))
    monkeypatch.setenv("ROBOTHOR_CODING_BACKEND", "codex")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-must-not-leak")

    claude_calls: list[Any] = []
    codex_calls: list[tuple[CodexInvocation, dict[str, str]]] = []

    async def fake_claude(inv, *, env, timeout_s, on_event=None):
        claude_calls.append(inv)
        raise AssertionError("Claude runner must not be called for a Codex job")

    async def fake_codex(inv, *, env, timeout_s, on_event=None):
        codex_calls.append((inv, env))
        if on_event is not None:
            on_event(ProgressEvent("init", "session started (gpt-6.2-astra)", THREAD_ID))
        return ClaudeResult(
            session_id=THREAD_ID,
            is_error=False,
            subtype="success",
            result_text="{}",
            total_cost_usd=0.0,
            num_turns=1,
            structured_output={
                "verdict": "APPROVE",
                "summary": "looks good",
                "issues": [],
                "prior_issues": [],
            },
            model="gpt-6.2-astra",
            models_used=["gpt-6.2-astra"],
        )

    mgr = CodingJobManager(
        store=MemoryJobStore(),
        runner=fake_claude,
        codex_runner=fake_codex,
        token_resolver=lambda tenant: None,
        github_token_resolver=lambda agent, tenant: "ghp_should_not_reach_review_child",
    )

    # Without auth.json, the job fails clearly before invoking Codex.
    job_missing = await mgr.start(
        tenant_id=TENANT,
        agent_id="pr-reviewer",
        task="review this PR",
        repo_path=str(git_repo),
        acceptance=Acceptance(require_commit=False),
        mode="review",
        model="gpt-6.2-astra",
        effort="high",
        json_schema={"type": "object"},
    )
    job_missing = await mgr.wait(job_missing.id, TENANT, timeout_s=10)
    assert job_missing.status == JobStatus.FAILED
    assert "auth.json" in job_missing.error
    assert not codex_calls

    # Once auth.json is present, the job runs through Codex with subscription auth only.
    (codex_home / "auth.json").write_text('{"tokens": {}}', encoding="utf-8")
    job = await mgr.start(
        tenant_id=TENANT,
        agent_id="pr-reviewer",
        task="review this PR",
        repo_path=str(git_repo),
        acceptance=Acceptance(require_commit=False),
        mode="review",
        model="gpt-6.2-astra",
        effort="high",
        grant_github=True,
        json_schema={"type": "object"},
    )
    job = await mgr.wait(job.id, TENANT, timeout_s=10)

    assert job.status == JobStatus.DONE, job.error
    assert not claude_calls
    assert len(codex_calls) == 1
    inv, passed_env = codex_calls[0]
    assert inv.model == "gpt-6.2-astra"
    assert inv.effort == "high"
    assert inv.mode == "review"
    assert "/etc/genus" in inv.denied_read_paths
    assert str(codex_home) in inv.denied_read_paths
    assert inv.writable_paths == ()
    assert passed_env["CODEX_HOME"] == str(codex_home)
    assert "OPENAI_API_KEY" not in passed_env
    assert "GH_TOKEN" not in passed_env
    assert job.result["backend"] == "codex"
    assert job.result["model"] == "gpt-6.2-astra"
    assert job.result["structured_output"]["verdict"] == "APPROVE"
    assert job.session_id == THREAD_ID
