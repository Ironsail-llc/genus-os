"""One ``codex exec`` invocation: argv, the JSONL stream parser, the subprocess.

Runs the Codex CLI headlessly for delegated coding and pull-request review jobs
using ChatGPT/Codex subscription auth (``CODEX_HOME/auth.json``). Modelled on
:mod:`robothor.engine.coding.runner`: ``create_subprocess_exec`` with no shell,
the prompt over stdin, process-group kill on timeout or cancellation, and
structured output via ``--output-schema`` / ``--output-last-message``.

Config isolation is in the argv: ``--ignore-user-config`` skips any personal
``config.toml`` while still reading ``CODEX_HOME/auth.json`` for subscription
auth, and ``--ignore-rules`` ignores user or repository execpolicy files.
Sandboxed invocations apply a named Codex permission profile
(``default_permissions="genus_job"``) that denies read access to all platform
and credential secret paths and keeps network egress disabled. ``review`` and
``readonly`` modes refuse to run without sandboxing.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from robothor.engine.coding.runner import (
    _EVENT_CHARS,
    _LINE_LIMIT,
    _SESSION_RE,
    _STDERR_TAIL,
    ClaudeCodeError,
    ClaudeResult,
    ProgressEvent,
    _clip,
    _kill_group,
    check_effort,
    check_mode,
)
from robothor.engine.coding.sandbox import collapse_paths

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

__all__ = [
    "BACKENDS",
    "CLAUDE_MODEL_ALIASES",
    "CodexInvocation",
    "CodexStreamParser",
    "build_codex_argv",
    "codex_cli_version",
    "normalize_backend",
    "resolve_backend",
    "resolve_codex_binary",
    "run_codex",
    "strip_codex_prefix",
]

#: Supported coding-job CLI backends.
BACKENDS: tuple[str, ...] = ("claude_code", "codex", "agy")

#: Short names accepted wherever a backend is named.
_BACKEND_ALIASES: dict[str, str] = {"claude": "claude_code"}

#: Claude Code CLI model aliases that are invalid for Codex CLI.
CLAUDE_MODEL_ALIASES: frozenset[str] = frozenset({"opus", "sonnet", "haiku"})


def strip_codex_prefix(model: str | None) -> str | None:
    """Remove a leading ``codex/`` provider prefix, or return None when empty."""
    cleaned = str(model or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("codex/"):
        cleaned = cleaned.removeprefix("codex/").strip()
    return cleaned or None


def normalize_backend(value: str | None) -> str | None:
    """``value`` as a member of :data:`BACKENDS`, None when empty; ValueError otherwise."""
    raw = str(value or "").strip().lower()
    if not raw:
        return None
    raw = _BACKEND_ALIASES.get(raw, raw)
    if raw not in BACKENDS:
        raise ValueError(f"unknown coding backend {value!r}; expected one of {', '.join(BACKENDS)}")
    return raw


def resolve_backend(
    *,
    model: str | None = None,
    configured: str | None = None,
    backend: str | None = None,
) -> str:
    """Pick ``claude_code``, ``codex`` or ``agy`` for one job.

    Precedence, first match wins:

    1. ``backend``: the job's own explicit choice (``claude`` is accepted for
       ``claude_code``).
    2. The model's name: a ``codex/<model>`` prefix selects the Codex CLI and a
       ``gemini-*`` model the Antigravity CLI, so an instance can run one
       workflow (such as PR review) on another CLI without changing the rest.
    3. ``ROBOTHOR_CODING_BACKEND`` (or ``configured``); empty is ``claude_code``.
    """
    explicit = normalize_backend(backend)
    if explicit:
        return explicit
    name = str(model or "").strip().lower()
    if name.startswith("codex/"):
        return "codex"
    if name.startswith("gemini-"):
        return "agy"
    if configured is None:
        from robothor.settings import get_settings

        configured = str(get_settings().coding.backend or "")
    return normalize_backend(configured) or "claude_code"


def resolve_codex_binary() -> str:
    """The Codex CLI to run: ``ROBOTHOR_CODEX_BIN``, PATH, then /opt/codex/bin/codex."""
    from robothor.settings import get_settings

    configured = get_settings().paths.codex_bin.strip()
    candidate = configured or "codex"
    found = shutil.which(candidate)
    if found:
        return found
    if candidate == "codex":
        baked = Path("/opt/codex/bin/codex")
        if baked.is_file() and os.access(baked, os.X_OK):
            return str(baked)
    raise ClaudeCodeError(
        f"Codex CLI not found ({candidate}). Install the Codex CLI or set ROBOTHOR_CODEX_BIN."
    )


async def codex_cli_version(timeout: float = 15.0) -> str:
    """``codex --version``, or raise ``ClaudeCodeError``/``RuntimeError``."""
    proc = await asyncio.create_subprocess_exec(
        resolve_codex_binary(),
        "--version",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(f"codex --version timed out after {timeout}s") from None
    if proc.returncode != 0:
        raise RuntimeError(
            (err or out).decode(errors="replace").strip() or "codex --version failed"
        )
    return out.decode(errors="replace").strip()


# ── argv ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CodexInvocation:
    """Everything one ``codex exec`` call needs, and nothing it may not have."""

    prompt: str
    cwd: Path | str
    binary: str | None = None
    model: str | None = None
    #: Reasoning effort passed via ``-c model_reasoning_effort="..."``.
    effort: str | None = None
    mode: str = "review"
    sandbox_required: bool = True
    allowed_domains: tuple[str, ...] = ()
    #: Paths denied read/write access (``"none"``) in Codex's permission profile.
    denied_read_paths: tuple[str, ...] = ()
    #: Paths granted write access in ``code`` mode (ignored in ``review``/``readonly``).
    writable_paths: tuple[str, ...] = ()
    system_prompt: str | None = None
    json_schema: dict[str, Any] | None = None
    resume_session_id: str | None = None


def _build_filesystem_toml(inv: CodexInvocation) -> str:
    """TOML inline table for ``permissions.genus_job.filesystem``."""
    entries: dict[str, str] = {"/": "read"}
    if inv.mode == "code":
        for raw in inv.writable_paths:
            path = str(raw).strip()
            if path.startswith("/"):
                entries[str(Path(path))] = "write"
    kept_denied = [Path(p) for p in collapse_paths(inv.denied_read_paths)]
    if kept_denied:
        # Deny wins over any broader or nested read/write rule.
        for existing in list(entries):
            existing_path = Path(existing)
            if any(
                existing_path == parent or parent in existing_path.parents for parent in kept_denied
            ):
                entries.pop(existing, None)
        for p in kept_denied:
            entries[str(p)] = "none"
    parts = [f"{json.dumps(k)} = {json.dumps(v)}" for k, v in entries.items()]
    return "{ " + ", ".join(parts) + " }"


def build_codex_argv(
    inv: CodexInvocation,
    *,
    schema_path: Path | None,
    last_message_path: Path,
) -> list[str]:
    """The argv for one headless, JSONL, config-isolated ``codex exec`` call."""
    check_mode(inv.mode)
    effort = check_effort(inv.effort)
    model = strip_codex_prefix(inv.model)
    if model and model.lower() in CLAUDE_MODEL_ALIASES:
        raise ValueError(
            f"Claude model alias {model!r} cannot be used with the codex backend; "
            "set ROBOTHOR_PR_REVIEW_MODEL (or the job model) to a Codex model id"
        )
    if inv.mode != "code" and not inv.sandbox_required:
        raise ValueError(
            f"Codex {inv.mode} jobs require sandboxing (ROBOTHOR_CODING_SANDBOX cannot be off)"
        )
    if inv.mode == "code" and inv.allowed_domains:
        raise ValueError(
            "Codex backend does not support per-domain network allowlists "
            "(ROBOTHOR_CODING_ALLOWED_DOMAINS); keep it empty or use the claude_code backend"
        )
    binary = inv.binary or resolve_codex_binary()

    resuming = bool(inv.resume_session_id)
    if resuming:
        assert inv.resume_session_id is not None
        if not _SESSION_RE.match(inv.resume_session_id):
            raise ValueError(f"not a session id: {inv.resume_session_id!r}")
        argv = [binary, "exec", "resume"]
    else:
        argv = [binary, "exec"]

    argv += [
        "--json",
        "--ignore-user-config",
        "--ignore-rules",
        "-c",
        'approval_policy="never"',
        "-c",
        'web_search="disabled"',
    ]

    if inv.sandbox_required:
        argv += [
            "-c",
            'default_permissions="genus_job"',
            "-c",
            f"permissions.genus_job.filesystem={_build_filesystem_toml(inv)}",
            "-c",
            "permissions.genus_job.network.enabled=false",
        ]
    else:
        argv += ["--dangerously-bypass-approvals-and-sandbox"]

    if not resuming:
        argv += ["--cd", str(inv.cwd)]

    if model:
        argv += ["--model", model]
    if effort:
        argv += ["-c", f'model_reasoning_effort="{effort}"']
    if schema_path is not None:
        argv += ["--output-schema", str(schema_path)]
    argv += ["--output-last-message", str(last_message_path)]

    if resuming:
        assert inv.resume_session_id is not None
        argv += [inv.resume_session_id, "-"]
    else:
        argv += ["-"]
    return argv


# ── Stream parser ────────────────────────────────────────────────────


class CodexStreamParser:
    """Turns ``codex exec --json`` JSONL lines into progress events and a result."""

    def __init__(self, *, model: str | None = None, expect_json: bool = False) -> None:
        self.session_id: str | None = None
        self.model: str | None = strip_codex_prefix(model)
        self._expect_json = expect_json
        self._turns = 0
        self._got_result = False
        self._error_message = ""
        self._last_agent_message = ""
        self._usage: dict[str, int] = {}

    def feed(self, line: str) -> list[ProgressEvent]:
        line = line.strip()
        if not line:
            return []
        try:
            data = json.loads(line)
        except ValueError:
            return []
        if not isinstance(data, dict):
            return []

        kind = data.get("type")
        if kind == "thread.started":
            tid = data.get("thread_id")
            if isinstance(tid, str) and tid:
                self.session_id = tid
            return [
                ProgressEvent(
                    "init",
                    f"session started ({self.model or 'codex'})",
                    self.session_id,
                )
            ]

        if kind == "turn.started":
            self._turns += 1
            return []

        if kind in ("item.started", "item.completed"):
            item = data.get("item")
            if not isinstance(item, dict):
                return []
            return self._handle_item(kind, item)

        if kind == "turn.completed":
            self._got_result = True
            self._error_message = ""
            raw_usage = data.get("usage")
            if isinstance(raw_usage, dict):
                for key, val in raw_usage.items():
                    if isinstance(val, int) and not isinstance(val, bool):
                        self._usage[str(key)] = self._usage.get(str(key), 0) + val
            return [ProgressEvent("result", "turn completed", self.session_id)]

        if kind == "turn.failed":
            self._got_result = False
            err = data.get("error")
            msg = err.get("message") if isinstance(err, dict) else str(err or "")
            self._error_message = str(msg or "codex turn failed")
            return [
                ProgressEvent("result", f"error: {_clip(self._error_message)}", self.session_id)
            ]

        if kind == "error":
            msg = data.get("message") or data.get("error") or "codex error"
            self._error_message = str(msg)
            return [
                ProgressEvent("result", f"error: {_clip(self._error_message)}", self.session_id)
            ]

        return []

    def _handle_item(self, event_kind: str, item: dict[str, Any]) -> list[ProgressEvent]:
        item_type = item.get("type")
        if item_type == "command_execution":
            cmd = str(item.get("command") or "")
            if event_kind == "item.started":
                return [ProgressEvent("tool_use", f"shell: {_clip(cmd)}", self.session_id)]
            exit_code = item.get("exit_code")
            if exit_code not in (0, None):
                out = _clip(str(item.get("aggregated_output") or f"exit {exit_code}"))
                return [ProgressEvent("tool_result", f"error: {out}", self.session_id)]
            return []

        if item_type == "agent_message" and event_kind == "item.completed":
            text = str(item.get("text") or "").strip()
            if text:
                self._last_agent_message = text
                return [ProgressEvent("text", _clip(text, _EVENT_CHARS), self.session_id)]
            return []

        if item_type == "file_change" and event_kind == "item.completed":
            changes = item.get("changes") or []
            if isinstance(changes, list) and changes:
                first = changes[0]
                path = first.get("path") if isinstance(first, dict) else str(first)
                return [
                    ProgressEvent("tool_use", f"file_change: {_clip(str(path))}", self.session_id)
                ]
        return []

    def finish(
        self,
        *,
        exit_code: int | None,
        stderr_tail: str,
        timed_out: bool,
        last_message_text: str | None,
    ) -> ClaudeResult:
        raw_text = (last_message_text or "").strip() or self._last_agent_message
        structured: Any = None
        if self._expect_json and raw_text:
            try:
                structured = json.loads(raw_text)
            except ValueError:
                structured = None

        is_error = bool(self._error_message) or timed_out or exit_code not in (0, None)
        if not self._got_result and not raw_text:
            is_error = True
        subtype = "timeout" if timed_out else ("error" if is_error else "success")
        result_text = self._error_message if (is_error and self._error_message) else raw_text
        models_used = [self.model] if self.model else []
        return ClaudeResult(
            session_id=self.session_id,
            is_error=is_error,
            subtype=subtype,
            result_text=result_text,
            total_cost_usd=0.0,
            num_turns=self._turns,
            structured_output=structured,
            permission_denials=[],
            exit_code=exit_code,
            timed_out=timed_out,
            stderr_tail=stderr_tail,
            got_result=self._got_result,
            model=self.model,
            models_used=models_used,
            usage=dict(self._usage),
        )


# ── The subprocess ────────────────────────────────────────────────────


def _compose_stdin(inv: CodexInvocation) -> str:
    if inv.system_prompt and not inv.resume_session_id:
        return f"{inv.system_prompt.strip()}\n\n{inv.prompt}"
    return inv.prompt


async def run_codex(
    inv: CodexInvocation,
    *,
    env: dict[str, str],
    timeout_s: float,
    on_event: Callable[[ProgressEvent], None] | None = None,
) -> ClaudeResult:
    """Run one ``codex exec`` call to completion, timeout, or cancellation."""
    tmpdir = tempfile.TemporaryDirectory(prefix="genus-codex-job-")
    try:
        tmp = Path(tmpdir.name)
        schema_path: Path | None = None
        if inv.json_schema is not None:
            schema_path = tmp / "output-schema.json"
            schema_path.write_text(
                json.dumps(inv.json_schema, separators=(",", ":")), encoding="utf-8"
            )
        last_message_path = tmp / "last-message.txt"

        argv = build_codex_argv(inv, schema_path=schema_path, last_message_path=last_message_path)
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(inv.cwd),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            limit=_LINE_LIMIT,
        )
        parser = CodexStreamParser(
            model=inv.model,
            expect_json=inv.json_schema is not None,
        )
        stderr_tail = ""
        stdin_payload = _compose_stdin(inv)

        def _emit(event: ProgressEvent) -> None:
            if on_event is None:
                return
            try:
                on_event(event)
            except Exception:  # noqa: BLE001 - a status hook must never kill the job
                logger.debug("codex progress hook failed", exc_info=True)

        async def _feed_stdin() -> None:
            assert proc.stdin is not None
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                proc.stdin.write(stdin_payload.encode())
                await proc.stdin.drain()
            with contextlib.suppress(Exception):
                proc.stdin.close()

        async def _read_stdout() -> None:
            assert proc.stdout is not None
            while True:
                try:
                    raw = await proc.stdout.readline()
                except ValueError:  # a single line over the limit: skip it
                    continue
                if not raw:
                    return
                for event in parser.feed(raw.decode(errors="replace")):
                    _emit(event)

        async def _read_stderr() -> None:
            nonlocal stderr_tail
            assert proc.stderr is not None
            while True:
                chunk = await proc.stderr.read(4096)
                if not chunk:
                    return
                stderr_tail = (stderr_tail + chunk.decode(errors="replace"))[-_STDERR_TAIL:]

        timed_out = False
        try:
            async with asyncio.timeout(timeout_s):
                await asyncio.gather(_feed_stdin(), _read_stdout(), _read_stderr())
                await proc.wait()
        except TimeoutError:
            timed_out = True
            logger.warning("codex exec timed out after %ss in %s; killing", timeout_s, inv.cwd)
            await _kill_group(proc)
        except asyncio.CancelledError:
            await _kill_group(proc)
            raise
        else:
            await _kill_group(proc)

        last_text: str | None = None
        if last_message_path.is_file():
            with contextlib.suppress(OSError):
                last_text = last_message_path.read_text(encoding="utf-8")

        return parser.finish(
            exit_code=proc.returncode,
            stderr_tail=stderr_tail,
            timed_out=timed_out,
            last_message_text=last_text,
        )
    finally:
        tmpdir.cleanup()
