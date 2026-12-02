"""Tests for git tools and no_main_branch_push guardrail."""

from __future__ import annotations

import subprocess
from unittest.mock import MagicMock, patch

import pytest

from robothor.engine.guardrails import GuardrailEngine


@pytest.fixture(autouse=True)
def explicit_sync_tool_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Supply the service identity expected by the legacy sync test shim."""

    import robothor.engine.tools as tools

    execute = tools._handle_sync_tool

    def _execute_as_service(name, args, **kwargs):
        kwargs.setdefault("user_role", "service")
        return execute(name, args, **kwargs)

    monkeypatch.setattr(tools, "_handle_sync_tool", _execute_as_service)


# ─── Guardrail: no_main_branch_push ─────────────────────────────────


class TestNoMainBranchPushGuardrail:
    def test_blocks_git_branch_main(self):
        engine = GuardrailEngine(enabled_policies=["no_main_branch_push"])
        result = engine.check_pre_execution("git_branch", {"branch_name": "main"})
        assert not result.allowed
        assert result.action == "blocked"
        assert "no_main_branch_push" in result.guardrail_name

    def test_blocks_git_branch_master(self):
        engine = GuardrailEngine(enabled_policies=["no_main_branch_push"])
        result = engine.check_pre_execution("git_branch", {"branch_name": "master"})
        assert not result.allowed

    def test_allows_git_branch_feature(self):
        engine = GuardrailEngine(enabled_policies=["no_main_branch_push"])
        result = engine.check_pre_execution(
            "git_branch", {"branch_name": "nightwatch/2026-03-04/fix-classifier"}
        )
        assert result.allowed

    def test_blocks_exec_git_push_main(self):
        engine = GuardrailEngine(enabled_policies=["no_main_branch_push"])
        result = engine.check_pre_execution("exec", {"command": "git push origin main"})
        assert not result.allowed
        assert "no_main_branch_push" in result.guardrail_name

    def test_blocks_exec_git_push_master(self):
        engine = GuardrailEngine(enabled_policies=["no_main_branch_push"])
        result = engine.check_pre_execution("exec", {"command": "git push origin master"})
        assert not result.allowed

    def test_allows_exec_git_push_feature(self):
        engine = GuardrailEngine(enabled_policies=["no_main_branch_push"])
        result = engine.check_pre_execution(
            "exec", {"command": "git push origin nightwatch/fix-thing"}
        )
        assert result.allowed

    def test_allows_non_git_tools(self):
        engine = GuardrailEngine(enabled_policies=["no_main_branch_push"])
        result = engine.check_pre_execution("read_file", {"path": "/tmp/x"})
        assert result.allowed

    def test_allows_git_status(self):
        engine = GuardrailEngine(enabled_policies=["no_main_branch_push"])
        result = engine.check_pre_execution("git_status", {})
        assert result.allowed

    def test_allows_git_diff(self):
        engine = GuardrailEngine(enabled_policies=["no_main_branch_push"])
        result = engine.check_pre_execution("git_diff", {"staged": True})
        assert result.allowed


# ─── Git tool schemas ────────────────────────────────────────────────


class TestGitToolSchemas:
    """Verify git tools are registered in the tool registry."""

    def test_git_tools_registered(self):
        with patch("robothor.api.mcp.get_tool_definitions", return_value=[]):
            from robothor.engine.tools import ToolRegistry

            registry = ToolRegistry()
            for tool_name in [
                "git_status",
                "git_diff",
                "git_branch",
                "git_commit",
                "git_push",
                "create_pull_request",
            ]:
                assert tool_name in registry._schemas, f"{tool_name} not in registry"

    def test_git_status_in_readonly(self):
        from robothor.engine.tools import READONLY_TOOLS

        assert "git_status" in READONLY_TOOLS
        assert "git_diff" in READONLY_TOOLS

    def test_git_write_tools_not_readonly(self):
        from robothor.engine.tools import READONLY_TOOLS

        assert "git_commit" not in READONLY_TOOLS
        assert "git_push" not in READONLY_TOOLS
        assert "git_branch" not in READONLY_TOOLS
        assert "create_pull_request" not in READONLY_TOOLS

    def test_git_tools_in_set(self):
        from robothor.engine.tools import GIT_TOOLS

        assert len(GIT_TOOLS) == 6
        assert "git_status" in GIT_TOOLS
        assert "create_pull_request" in GIT_TOOLS


# ─── Git tool executors (mocked subprocess) ─────────────────────────


class TestGitStatusExecutor:
    @pytest.mark.asyncio
    async def test_git_status_success(self):
        mock_result = MagicMock()
        mock_result.stdout = "## main\n M file.py\n?? new.txt"
        mock_result.returncode = 0

        with patch(
            "robothor.engine.tools.handlers.git.subprocess.run", return_value=mock_result
        ) as mock_run:
            from robothor.engine.tools import _handle_sync_tool

            result = _handle_sync_tool("git_status", {}, workspace="/tmp/repo")
            assert result["exit_code"] == 0
            assert "file.py" in result["status"]
            mock_run.assert_called_once()

    @pytest.mark.asyncio
    async def test_git_status_custom_path(self):
        mock_result = MagicMock()
        mock_result.stdout = "## main"
        mock_result.returncode = 0

        with patch(
            "robothor.engine.tools.handlers.git.subprocess.run", return_value=mock_result
        ) as mock_run:
            from robothor.engine.tools import _handle_sync_tool

            _handle_sync_tool("git_status", {"path": "/custom/repo"}, workspace="/tmp/repo")
            call_args = mock_run.call_args
            assert call_args.kwargs.get("cwd") == "/custom/repo"


class TestGitDiffExecutor:
    def test_git_diff_unstaged(self):
        mock_result = MagicMock()
        mock_result.stdout = "diff --git a/file.py b/file.py\n+new line"
        mock_result.returncode = 0

        with patch(
            "robothor.engine.tools.handlers.git.subprocess.run", return_value=mock_result
        ) as mock_run:
            from robothor.engine.tools import _handle_sync_tool

            result = _handle_sync_tool("git_diff", {}, workspace="/tmp/repo")
            assert result["exit_code"] == 0
            assert "+new line" in result["diff"]
            cmd = mock_run.call_args[0][0]
            assert "--cached" not in cmd

    def test_git_diff_staged(self):
        mock_result = MagicMock()
        mock_result.stdout = "staged changes"
        mock_result.returncode = 0

        with patch(
            "robothor.engine.tools.handlers.git.subprocess.run", return_value=mock_result
        ) as mock_run:
            from robothor.engine.tools import _handle_sync_tool

            _handle_sync_tool("git_diff", {"staged": True}, workspace="/tmp/repo")
            cmd = mock_run.call_args[0][0]
            assert "--cached" in cmd


class TestGitBranchExecutor:
    def test_create_branch_success(self):
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stderr = ""

        with patch("robothor.engine.tools.handlers.git.subprocess.run", return_value=mock_result):
            from robothor.engine.tools import _handle_sync_tool

            result = _handle_sync_tool(
                "git_branch",
                {"branch_name": "nightwatch/2026-03-04/fix"},
                workspace="/tmp/repo",
            )
            assert result["created"] is True
            assert result["branch"] == "nightwatch/2026-03-04/fix"

    def test_rejects_main_branch(self):
        from robothor.engine.tools import _handle_sync_tool

        result = _handle_sync_tool("git_branch", {"branch_name": "main"}, workspace="/tmp/repo")
        assert "error" in result
        assert "protected" in result["error"]

    def test_rejects_master_branch(self):
        from robothor.engine.tools import _handle_sync_tool

        result = _handle_sync_tool("git_branch", {"branch_name": "master"}, workspace="/tmp/repo")
        assert "error" in result

    def test_missing_branch_name(self):
        from robothor.engine.tools import _handle_sync_tool

        result = _handle_sync_tool("git_branch", {}, workspace="/tmp/repo")
        assert "error" in result


class TestGitCommitExecutor:
    def test_commit_success_with_files(self):
        # Mock branch check, git add, git commit, and rev-parse
        branch_result = MagicMock(stdout="nightwatch/fix\n", returncode=0)
        add_result = MagicMock(returncode=0, stderr="")
        commit_result = MagicMock(
            returncode=0, stdout="[nightwatch/fix abc1234] fix thing\n", stderr=""
        )
        hash_result = MagicMock(stdout="abc1234567890\n", returncode=0)

        call_count = 0
        results = [branch_result, add_result, commit_result, hash_result]

        def side_effect(*args, **kwargs):
            nonlocal call_count
            r = results[call_count]
            call_count += 1
            return r

        with patch("robothor.engine.tools.handlers.git.subprocess.run", side_effect=side_effect):
            from robothor.engine.tools import _handle_sync_tool

            result = _handle_sync_tool(
                "git_commit",
                {"message": "fix: thing", "files": ["file.py"]},
                workspace="/tmp/repo",
            )
            assert result["committed"] is True
            assert result["sha"] == "abc123456789"

    def test_commit_rejects_main_branch(self):
        branch_result = MagicMock(stdout="main\n", returncode=0)

        with patch("robothor.engine.tools.handlers.git.subprocess.run", return_value=branch_result):
            from robothor.engine.tools import _handle_sync_tool

            result = _handle_sync_tool(
                "git_commit",
                {"message": "fix: thing"},
                workspace="/tmp/repo",
            )
            assert "error" in result
            assert "protected" in result["error"]

    def test_commit_stages_all_when_no_files(self):
        branch_result = MagicMock(stdout="feature\n", returncode=0)
        add_result = MagicMock(returncode=0, stderr="")
        commit_result = MagicMock(returncode=0, stdout="committed", stderr="")
        hash_result = MagicMock(stdout="abc1234567890\n", returncode=0)

        calls = []

        def side_effect(cmd, **kwargs):
            calls.append(cmd)
            results = [branch_result, add_result, commit_result, hash_result]
            return results[len(calls) - 1]

        with patch("robothor.engine.tools.handlers.git.subprocess.run", side_effect=side_effect):
            from robothor.engine.tools import _handle_sync_tool

            _handle_sync_tool(
                "git_commit",
                {"message": "fix: thing"},
                workspace="/tmp/repo",
            )
            # Second call should be git add -A
            assert calls[1] == ["git", "add", "-A"]

    def test_commit_requires_message(self):
        from robothor.engine.tools import _handle_sync_tool

        result = _handle_sync_tool("git_commit", {}, workspace="/tmp/repo")
        assert "error" in result
        assert "message" in result["error"]


class FakeGit:
    """Answers git subprocess calls by command, and records each call with its timeout."""

    BRANCH = "nightwatch/fix"
    SHA = "abc1234567890abc1234567890abc1234567890a"
    FETCH_URL = "https://example.com/upstream/repo.git"

    def __init__(
        self,
        *,
        remote_sha=SHA,
        push_urls=None,
        fail=None,
        head_rc=0,
        detached=False,
        slow=False,
        not_a_repo=False,
    ):
        self.remote_sha = remote_sha
        self.push_urls = push_urls or [self.FETCH_URL]
        self.fail = fail or {}
        self.head_rc = head_rc
        self.detached = detached
        self.not_a_repo = not_a_repo
        # slow: every call takes its whole timeout on the fake clock
        self.slow = slow
        self.now = 1000.0
        self.calls: list[tuple[list[str], float]] = []

    def _ok(self, stdout="", returncode=0, stderr=""):
        return MagicMock(stdout=stdout, returncode=returncode, stderr=stderr)

    def __call__(self, cmd, *a, **kwargs):
        self.calls.append((cmd, kwargs.get("timeout")))
        if self.slow:
            self.now += kwargs.get("timeout") or 0
        verb = cmd[1]
        failure = self.fail.get(verb)
        if callable(failure) and not isinstance(failure, BaseException):
            failure = failure(cmd)
        if isinstance(failure, BaseException):
            raise failure
        if failure:
            return self._ok(returncode=128, stderr=failure)
        if cmd[1:] == ["symbolic-ref", "-q", "HEAD"]:
            if self.not_a_repo:
                return self._ok(
                    returncode=128,
                    stderr="fatal: not a git repository (or any of the parent directories): .git\n",
                )
            if self.detached:
                return self._ok(returncode=1)
            return self._ok(f"refs/heads/{self.BRANCH}\n")
        if cmd[1:] == ["rev-parse", "--verify", f"refs/heads/{self.BRANCH}^{{commit}}"]:
            return self._ok(f"{self.SHA}\n", returncode=self.head_rc)
        if verb == "push":
            return self._ok("pushed\n")
        if cmd[1:3] == ["remote", "get-url"]:
            return self._ok("".join(f"{u}\n" for u in self.push_urls))
        if verb == "ls-remote":
            out = f"{self.remote_sha}\trefs/heads/{self.BRANCH}\n" if self.remote_sha else ""
            return self._ok(out)
        if verb == "branch":
            return self._ok()
        raise AssertionError(f"unexpected git call {cmd}")

    def commands(self, verb):
        return [c for c, _ in self.calls if c[1] == verb]


def _push(fake, args=None):
    with (
        patch("robothor.engine.tools.handlers.git.subprocess.run", side_effect=fake),
        patch("robothor.engine.tools.handlers.git.time.monotonic", side_effect=lambda: fake.now),
    ):
        from robothor.engine.tools import _handle_sync_tool

        return _handle_sync_tool("git_push", args or {}, workspace="/tmp/repo")


class TestGitPushExecutor:
    BRANCH = FakeGit.BRANCH
    SHA = FakeGit.SHA

    def test_push_success(self):
        result = _push(FakeGit())
        assert result["pushed"] is True
        assert result["verified"] is True
        assert result["branch"] == self.BRANCH

    def test_push_pins_the_commit_of_the_branch_it_publishes(self):
        """Branch and commit come from one symbolic ref, so they cannot disagree."""
        fake = FakeGit()
        _push(fake)
        assert [c for c, _ in fake.calls][:3] == [
            ["git", "symbolic-ref", "-q", "HEAD"],
            ["git", "rev-parse", "--verify", f"refs/heads/{self.BRANCH}^{{commit}}"],
            ["git", "push", "origin", f"{self.SHA}:refs/heads/{self.BRANCH}"],
        ]
        assert not [c for c, _ in fake.calls if c[1:] == ["rev-parse", "HEAD"]]

    def test_detached_head_pushes_nothing(self):
        """A detached HEAD has no branch to publish; it must not create refs/heads/HEAD."""
        fake = FakeGit(detached=True)
        result = _push(fake)
        assert fake.commands("push") == []
        assert "error" in result
        assert result.get("pushed") is not True

    def test_path_that_is_not_a_repository_says_so(self):
        """symbolic-ref exits 128 outside a repository: that is not a detached HEAD."""
        fake = FakeGit(not_a_repo=True)
        result = _push(fake)
        assert fake.commands("push") == []
        assert result.get("pushed") is not True
        assert "not a git repository" in result["error"]
        assert "detached" not in result["error"]

    def test_detached_head_error_names_it(self):
        result = _push(FakeGit(detached=True))
        assert "detached" in result["error"]

    def test_push_url_with_a_space_is_one_destination(self):
        mirror = "../release mirror.git"
        fake = FakeGit(push_urls=[mirror])
        result = _push(fake)
        assert fake.commands("ls-remote") == [
            ["git", "ls-remote", mirror, f"refs/heads/{self.BRANCH}"]
        ]
        assert result["verified"] is True

    def test_readback_of_many_push_urls_shares_one_time_budget(self):
        """Six slow push URLs may not take longer than the readback's reserved time."""
        from robothor.engine.tools.handlers.git import VERIFY_REMOTE_TIMEOUT_S

        urls = [f"https://example.com/mirror-{i}/repo.git" for i in range(6)]
        fake = FakeGit(push_urls=urls, slow=True)
        result = _push(fake)
        readback = sum(t for c, t in fake.calls if c[1] == "ls-remote")
        assert readback <= VERIFY_REMOTE_TIMEOUT_S
        assert result["verified"] is False
        assert result["outcome_unknown"] is True

    def test_readback_errors_never_carry_url_credentials(self):
        """A push URL's userinfo must not reach the tool error (or any other field)."""
        urls = [
            "https://alice:s3cret-pass@example.com/a/repo.git",
            "https://ghp_tokenonly0123456789@example.com/b/repo.git",
        ]
        for url in urls:
            secret = url.split("//")[1].split("@")[0]
            timed_out = FakeGit(
                push_urls=[url],
                fail={"ls-remote": lambda cmd: subprocess.TimeoutExpired(cmd, 20)},
            )
            refused = FakeGit(
                push_urls=[url], fail={"ls-remote": f"fatal: unable to access '{url}/': 403"}
            )
            for fake in (timed_out, refused):
                result = _push(fake)
                assert result["outcome_unknown"] is True
                assert secret not in repr(result)

    def test_push_verifies_every_push_url(self):
        """origin's push URL (a fork, say) is where the ref landed, not its fetch URL."""
        fork = "https://example.com/fork/repo.git"
        fake = FakeGit(push_urls=[fork])
        result = _push(fake)
        assert fake.commands("ls-remote") == [
            ["git", "ls-remote", fork, f"refs/heads/{self.BRANCH}"]
        ]
        assert fake.commands("remote") == [
            ["git", "remote", "get-url", "--push", "--all", "origin"]
        ]
        assert result["verified"] is True

    def test_push_sets_upstream_after_a_verified_push(self):
        fake = FakeGit()
        _push(fake)
        assert fake.commands("branch") == [
            ["git", "branch", f"--set-upstream-to=origin/{self.BRANCH}", self.BRANCH]
        ]

    def test_push_without_upstream_leaves_tracking_alone(self):
        fake = FakeGit()
        result = _push(fake, {"set_upstream": False})
        assert fake.commands("branch") == []
        assert result["verified"] is True

    def test_push_unverified_when_remote_head_differs(self):
        """A zero exit code with another commit on the remote is not success."""
        result = _push(FakeGit(remote_sha="deadbeef" * 5))
        assert result["pushed"] is False
        assert result["verified"] is False
        assert result["remote_head"].startswith("deadbeef")
        assert "outcome_unknown" not in result

    def test_push_unverified_when_branch_absent_remotely(self):
        """An empty ls-remote (branch never reached the remote) is not success."""
        result = _push(FakeGit(remote_sha=""))
        assert result["pushed"] is False
        assert result["verified"] is False
        assert "did not land" in result["error"]
        assert "outcome_unknown" not in result

    def test_failed_ls_remote_is_an_unknown_outcome(self):
        """A failed ls-remote says nothing about the push: the ledger must hold it uncertain."""
        result = _push(FakeGit(fail={"ls-remote": "fatal: could not read from remote"}))
        assert result["pushed"] is False
        assert result["verified"] is False
        assert result["outcome_unknown"] is True
        assert "verification failed" in result["error"]
        assert "could not read from remote" in result["error"]
        assert "did not land" not in result["error"]

    def test_failed_push_url_lookup_is_an_unknown_outcome(self):
        result = _push(FakeGit(fail={"remote": "fatal: no such remote"}))
        assert result["outcome_unknown"] is True
        assert "verification failed" in result["error"]

    def test_ls_remote_timeout_is_an_unknown_outcome(self):
        result = _push(FakeGit(fail={"ls-remote": subprocess.TimeoutExpired(["git"], 20)}))
        assert result["verified"] is False
        assert result["outcome_unknown"] is True

    def test_unreadable_head_pushes_nothing(self):
        fake = FakeGit(head_rc=128)
        result = _push(fake)
        assert "error" in result
        assert fake.commands("push") == []
        assert "outcome_unknown" not in result

    def test_push_and_verification_fit_inside_the_default_tool_deadline(self):
        """The handler's own timeouts must end before the registry cancels the call.

        An outer cancellation records the push as uncertain and fences later
        writes; the handler's own timeout returns a clean error instead.
        """
        from robothor.engine.models import AgentConfig
        from robothor.engine.tool_timeouts import resolve_tool_timeout

        fake = FakeGit()
        _push(fake)
        deadline = resolve_tool_timeout(
            "git_push", AgentConfig.__dataclass_fields__["tool_timeout_seconds"].default
        )
        assert sum(t for _, t in fake.calls) < deadline

    async def test_push_fits_inside_a_shorter_configured_deadline(self):
        from robothor.engine.spawn_cancel import tool_deadline
        from robothor.engine.tools.dispatch import ToolContext
        from robothor.engine.tools.handlers.git import HANDLERS

        fake = FakeGit()
        with (
            patch("robothor.engine.tools.handlers.git.subprocess.run", side_effect=fake),
            tool_deadline(60),
        ):
            result = await HANDLERS["git_push"]({}, ToolContext(workspace="/tmp/repo"))
        assert result["verified"] is True
        assert sum(t for _, t in fake.calls) < 60

    async def test_push_refuses_when_the_deadline_leaves_no_time_to_verify(self):
        from robothor.engine.spawn_cancel import tool_deadline
        from robothor.engine.tools.dispatch import ToolContext
        from robothor.engine.tools.handlers.git import HANDLERS

        fake = FakeGit()
        with (
            patch("robothor.engine.tools.handlers.git.subprocess.run", side_effect=fake),
            tool_deadline(20),
        ):
            result = await HANDLERS["git_push"]({}, ToolContext(workspace="/tmp/repo"))
        assert fake.commands("push") == []
        assert "tool_timeout_seconds" in result["error"]

    def test_push_rejects_main(self):
        branch_result = MagicMock(stdout="refs/heads/main\n", returncode=0)

        with patch("robothor.engine.tools.handlers.git.subprocess.run", return_value=branch_result):
            from robothor.engine.tools import _handle_sync_tool

            result = _handle_sync_tool("git_push", {}, workspace="/tmp/repo")
            assert "error" in result
            assert "protected" in result["error"]

    def test_push_rejects_master(self):
        branch_result = MagicMock(stdout="refs/heads/master\n", returncode=0)

        with patch("robothor.engine.tools.handlers.git.subprocess.run", return_value=branch_result):
            from robothor.engine.tools import _handle_sync_tool

            result = _handle_sync_tool("git_push", {}, workspace="/tmp/repo")
            assert "error" in result


class TestCreatePullRequestExecutor:
    def test_create_pr_success(self):
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "https://github.com/org/repo/pull/42\n"
        mock_result.stderr = ""

        with patch(
            "robothor.engine.tools.handlers.git.subprocess.run", return_value=mock_result
        ) as mock_run:
            from robothor.engine.tools import _handle_sync_tool

            result = _handle_sync_tool(
                "create_pull_request",
                {"title": "fix: thing", "body": "Fixed the thing"},
                workspace="/tmp/repo",
            )
            assert result["created"] is True
            assert result["draft"] is True
            assert "42" in result["url"]

            # Verify --draft flag
            cmd = mock_run.call_args[0][0]
            assert "--draft" in cmd

    def test_pr_always_includes_nightwatch_label(self):
        mock_result = MagicMock(returncode=0, stdout="https://github.com/pull/1\n", stderr="")

        with patch(
            "robothor.engine.tools.handlers.git.subprocess.run", return_value=mock_result
        ) as mock_run:
            from robothor.engine.tools import _handle_sync_tool

            _handle_sync_tool(
                "create_pull_request",
                {"title": "fix", "body": "body", "labels": ["bug"]},
                workspace="/tmp/repo",
            )
            cmd = mock_run.call_args[0][0]
            label_idx = cmd.index("--label")
            labels = cmd[label_idx + 1]
            assert "nightwatch" in labels
            assert "bug" in labels

    def test_pr_requires_title(self):
        from robothor.engine.tools import _handle_sync_tool

        result = _handle_sync_tool(
            "create_pull_request",
            {"body": "body"},
            workspace="/tmp/repo",
        )
        assert "error" in result

    def test_pr_failure(self):
        mock_result = MagicMock(returncode=1, stdout="", stderr="no remote configured")

        with patch("robothor.engine.tools.handlers.git.subprocess.run", return_value=mock_result):
            from robothor.engine.tools import _handle_sync_tool

            result = _handle_sync_tool(
                "create_pull_request",
                {"title": "fix", "body": "body"},
                workspace="/tmp/repo",
            )
            assert "error" in result
