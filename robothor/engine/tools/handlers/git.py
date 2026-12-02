"""Git tool handlers — status, diff, branch, commit, push, create_pull_request."""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import time
from typing import TYPE_CHECKING, Any

from robothor.engine.tools.constants import PROTECTED_BRANCHES

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Callable

    from robothor.engine.tools.dispatch import ToolContext

HANDLERS: dict[str, Any] = {}

# git_push's own subprocess timeouts. Every step but the push is fixed; the
# push gets what is left of the tool's deadline after them (at most
# PUSH_TIMEOUT_S), so a slow push ends in this handler's clean error rather
# than an outer cancellation, which records the push as uncertain and fences
# later writes. With the 120s default deadline the steps total 110s.
PUSH_TIMEOUT_S = 70
GIT_STEP_TIMEOUT_S = 5  # branch, HEAD, push URLs, upstream
VERIFY_REMOTE_TIMEOUT_S = 20  # ls-remote, shared across origin's push URLs
_FIXED_STEPS_S = 4 * GIT_STEP_TIMEOUT_S + VERIFY_REMOTE_TIMEOUT_S
_DEADLINE_MARGIN_S = 5
MIN_PUSH_TIMEOUT_S = 10


def _handler(name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        HANDLERS[name] = fn
        return fn

    return decorator


@_handler("git_status")
async def _git_status(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    repo_path = args.get("path") or ctx.workspace or None

    def _run() -> dict[str, Any]:
        try:
            proc = subprocess.run(
                ["git", "status", "--porcelain", "-b"],
                capture_output=True,
                text=True,
                timeout=10,
                cwd=repo_path,
            )
            return {"status": proc.stdout.strip(), "exit_code": proc.returncode}
        except Exception as e:
            return {"error": f"git status failed: {e}"}

    return await asyncio.to_thread(_run)


@_handler("git_diff")
async def _git_diff(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    repo_path = args.get("path") or ctx.workspace or None
    staged = args.get("staged", False)

    def _run() -> dict[str, Any]:
        cmd = ["git", "diff"]
        if staged:
            cmd.append("--cached")
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=10,
                cwd=repo_path,
            )
            return {"diff": proc.stdout[:20000], "exit_code": proc.returncode}
        except Exception as e:
            return {"error": f"git diff failed: {e}"}

    return await asyncio.to_thread(_run)


@_handler("git_branch")
async def _git_branch(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    repo_path = args.get("path") or ctx.workspace or None
    branch_name = args.get("branch_name", "")

    def _run() -> dict[str, Any]:
        if not branch_name:
            return {"error": "branch_name is required"}
        if branch_name in PROTECTED_BRANCHES:
            return {"error": f"Cannot create/switch to protected branch: {branch_name}"}
        try:
            proc = subprocess.run(
                ["git", "checkout", "-b", branch_name],
                capture_output=True,
                text=True,
                timeout=10,
                cwd=repo_path,
            )
            if proc.returncode != 0:
                return {"error": f"git checkout -b failed: {proc.stderr.strip()}"}
            return {"branch": branch_name, "created": True}
        except Exception as e:
            return {"error": f"git branch failed: {e}"}

    return await asyncio.to_thread(_run)


@_handler("git_commit")
async def _git_commit(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    repo_path = args.get("path") or ctx.workspace or None
    message = args.get("message", "")
    files = args.get("files", [])

    def _run() -> dict[str, Any]:
        if not message:
            return {"error": "commit message is required"}

        # Check current branch — reject commits on protected branches
        try:
            branch_proc = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
                cwd=repo_path,
            )
            current_branch = branch_proc.stdout.strip()
            if current_branch in PROTECTED_BRANCHES:
                return {"error": f"Cannot commit on protected branch: {current_branch}"}
        except (OSError, subprocess.SubprocessError) as e:
            # Fail-open, as before, but never silently: the guard did not run.
            logger.warning("git_commit: protected-branch check skipped in %s: %s", repo_path, e)

        try:
            # Stage files
            if files:
                stage_proc = subprocess.run(
                    ["git", "add"] + files,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    cwd=repo_path,
                )
            else:
                stage_proc = subprocess.run(
                    ["git", "add", "-A"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    cwd=repo_path,
                )
            if stage_proc.returncode != 0:
                return {"error": f"git add failed: {stage_proc.stderr.strip()}"}

            # Commit
            commit_proc = subprocess.run(
                ["git", "commit", "-m", message],
                capture_output=True,
                text=True,
                timeout=15,
                cwd=repo_path,
            )
            if commit_proc.returncode != 0:
                return {"error": f"git commit failed: {commit_proc.stderr.strip()}"}

            # Get commit hash
            hash_proc = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
                cwd=repo_path,
            )
            return {
                "committed": True,
                "message": message,
                "sha": hash_proc.stdout.strip()[:12],
                "output": commit_proc.stdout.strip()[:1000],
            }
        except Exception as e:
            return {"error": f"git commit failed: {e}"}

    return await asyncio.to_thread(_run)


def _git(cmd: list[str], timeout: float, cwd: str | None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *cmd], capture_output=True, text=True, timeout=timeout, cwd=cwd)


#: A URL's userinfo (``user:password@`` or a bare ``token@``): a push URL can
#: carry a credential, and git echoes URLs in its errors.
_URL_USERINFO = re.compile(r"(?<=://)[^/@\s]+(?=@)")


def _scrub(text: str) -> str:
    """Git output fit for a tool error: URL credentials and secret shapes removed."""
    from robothor.secrets.redaction import redact

    return redact(_URL_USERINFO.sub("***", text))


def _remote_heads(repo_path: str | None, branch: str) -> list[str] | str:
    """The head of ``branch`` at each of origin's push URLs ("" where it is absent).

    ``git push origin`` writes to origin's push URLs, which may differ from
    its fetch URL (a fork), so each one is read, all within one
    VERIFY_REMOTE_TIMEOUT_S budget. A failure is returned as a message with
    no URL credentials in it: it leaves the push's outcome unknown.
    """
    try:
        urls_proc = _git(
            ["remote", "get-url", "--push", "--all", "origin"], GIT_STEP_TIMEOUT_S, repo_path
        )
    except subprocess.TimeoutExpired:
        return f"git remote get-url timed out after {GIT_STEP_TIMEOUT_S}s"
    except Exception as e:
        return _scrub(f"git remote get-url: {type(e).__name__}: {e}")
    if urls_proc.returncode != 0:
        return _scrub(f"git remote get-url: {urls_proc.stderr.strip()}")
    # One URL per line: a local path may contain spaces.
    urls = [u.strip() for u in urls_proc.stdout.splitlines() if u.strip()]
    if not urls:
        return "origin has no push URL"
    budget_ends = time.monotonic() + VERIFY_REMOTE_TIMEOUT_S
    heads: list[str] = []
    for url in urls:
        left = budget_ends - time.monotonic()
        if left <= 0:
            return f"reading the branch back took over {VERIFY_REMOTE_TIMEOUT_S}s"
        try:
            proc = _git(["ls-remote", url, f"refs/heads/{branch}"], left, repo_path)
        except subprocess.TimeoutExpired:
            # The exception's text holds the command, URL and all: never echo it.
            return f"git ls-remote timed out after {left:.0f}s"
        except Exception as e:
            return _scrub(f"git ls-remote: {type(e).__name__}")
        if proc.returncode != 0:
            return _scrub(f"git ls-remote: {proc.stderr.strip()}")
        out = proc.stdout.strip()
        heads.append(out.split()[0] if out else "")
    return heads


@_handler("git_push")
async def _git_push(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    from robothor.engine.spawn_cancel import tool_seconds_left

    repo_path = args.get("path") or ctx.workspace or None
    set_upstream = args.get("set_upstream", True)

    push_timeout: float = PUSH_TIMEOUT_S
    left = tool_seconds_left()
    if left is not None:
        push_timeout = min(PUSH_TIMEOUT_S, left - _FIXED_STEPS_S - _DEADLINE_MARGIN_S)
        if push_timeout < MIN_PUSH_TIMEOUT_S:
            return {
                "error": (
                    f"Not pushed: {left:.0f}s left under this tool's deadline is too short "
                    "to push and verify; raise the agent's tool_timeout_seconds"
                ),
                "retryable": False,
            }

    def _run() -> dict[str, Any]:
        # The branch HEAD is on; a detached HEAD has none and is refused (an
        # explicit refspec would otherwise create a remote branch named HEAD).
        try:
            ref_proc = _git(["symbolic-ref", "-q", "HEAD"], GIT_STEP_TIMEOUT_S, repo_path)
        except Exception as e:
            return {"error": f"Failed to determine current branch: {e}"}
        ref = ref_proc.stdout.strip()
        # symbolic-ref -q exits 1 only for a detached HEAD; anything else (128
        # outside a repository) is git's own error, reported as such.
        if ref_proc.returncode not in (0, 1):
            return {"error": _scrub(f"Not pushed: {ref_proc.stderr.strip()}")}
        if ref_proc.returncode != 0 or not ref.startswith("refs/heads/"):
            return {"error": "Not pushed: HEAD is detached; check out a branch first"}
        current_branch = ref.removeprefix("refs/heads/")
        if current_branch in PROTECTED_BRANCHES:
            return {"error": f"Cannot push to protected branch: {current_branch}"}

        # Resolve the commit from that exact ref, once, and push the commit: a
        # commit or branch switch in this checkout meanwhile changes neither
        # what is sent nor what is checked.
        try:
            head_proc = _git(
                ["rev-parse", "--verify", f"{ref}^{{commit}}"], GIT_STEP_TIMEOUT_S, repo_path
            )
            sha = head_proc.stdout.strip()
            if head_proc.returncode != 0 or not sha:
                return {"error": f"Not pushed: cannot read {ref}: {head_proc.stderr.strip()}"}
        except Exception as e:
            return {"error": f"Not pushed: cannot read {ref}: {e}"}

        try:
            proc = _git(
                ["push", "origin", f"{sha}:refs/heads/{current_branch}"], push_timeout, repo_path
            )
            if proc.returncode != 0:
                return {"error": _scrub(f"git push failed: {proc.stderr.strip()}")}
        except subprocess.TimeoutExpired:
            return {"error": f"git push failed: timed out after {push_timeout:.0f}s"}
        except Exception as e:
            return {"error": _scrub(f"git push failed: {e}")}

        # A zero exit code is not proof the push landed: read the branch back
        # from where it was pushed. (A replayed result never reaches this
        # handler; the effect layer never replays git_push, see effects.)
        heads = _remote_heads(repo_path, current_branch)
        if isinstance(heads, str):
            return {
                "pushed": False,
                "verified": False,
                "outcome_unknown": True,
                "branch": current_branch,
                "sha": sha[:12],
                "error": (
                    f"push reported success but verification failed: {heads}. "
                    "Whether the push landed is unknown."
                ),
            }
        if not all(heads):
            return {
                "pushed": False,
                "verified": False,
                "branch": current_branch,
                "local_head": sha[:12],
                "remote_head": None,
                "error": "push reported success but the branch is absent on origin - the push did not land",
            }
        other = next((h for h in heads if h != sha), None)
        if other:
            return {
                "pushed": False,
                "verified": False,
                "branch": current_branch,
                "local_head": sha[:12],
                "remote_head": other[:12],
                "error": (
                    f"origin's {current_branch} is at {other[:12]}, not the pushed commit "
                    f"{sha[:12]}: the push did not land, or the branch moved since"
                ),
            }

        result: dict[str, Any] = {
            "pushed": True,
            "verified": True,
            "branch": current_branch,
            "sha": sha[:12],
            "output": proc.stdout.strip()[:1000],
        }
        if set_upstream:
            # Pushing a commit (not the branch) does not set tracking; set it here.
            try:
                up = _git(
                    ["branch", f"--set-upstream-to=origin/{current_branch}", current_branch],
                    GIT_STEP_TIMEOUT_S,
                    repo_path,
                )
                result["upstream_set"] = up.returncode == 0
            except Exception:
                result["upstream_set"] = False
        return result

    return await asyncio.to_thread(_run)


@_handler("create_pull_request")
async def _create_pull_request(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    repo_path = args.get("path") or ctx.workspace or None
    title = args.get("title", "")
    body = args.get("body", "")
    base = args.get("base", "main")
    labels = args.get("labels", [])

    def _run() -> dict[str, Any]:
        if not title:
            return {"error": "PR title is required"}

        # Always add 'nightwatch' label
        all_labels = list(set(["nightwatch"] + labels))
        label_arg = ",".join(all_labels)

        try:
            cmd = [
                "gh",
                "pr",
                "create",
                "--draft",
                "--title",
                title,
                "--body",
                body,
                "--base",
                base,
                "--label",
                label_arg,
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=30,
                cwd=repo_path,
            )
            if proc.returncode != 0:
                return {"error": f"gh pr create failed: {proc.stderr.strip()}"}
            pr_url = proc.stdout.strip()
            return {"created": True, "url": pr_url, "title": title, "draft": True}
        except Exception as e:
            return {"error": f"create_pull_request failed: {e}"}

    return await asyncio.to_thread(_run)
