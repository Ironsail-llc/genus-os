"""One ``agy`` (Antigravity CLI) headless invocation: argv, stream-json parser, subprocess.

Mirrors :mod:`robothor.engine.coding.runner` so :class:`CodingJobManager` and the
PR reviewer suite can drive either Claude Code (``claude``) or Antigravity CLI
(``agy``) with the same lifecycle, progress events, structured output, and
process-group timeout/cancellation guarantees.

Key differences from ``claude -p``:

* **Input framing.** ``agy --input-format stream-json --output-format stream-json``
  reads one NDJSON user message per turn from stdin (``{"event": "user",
  "message": {"content": ...}}``) and exits once stdin closes and the turn
  completes. Keeping the prompt on stdin avoids ``ARG_MAX`` limits and keeps it
  out of ``/proc/<pid>/cmdline``.
* **Model + effort resolution.** Model slugs such as ``gemini-4-neon-high``
  already encode an effort suffix; ``agy`` rejects passing a conflicting
  ``--effort`` alongside a suffixed slug (e.g. ``--model gemini-4-neon-high
  --effort xhigh``). :func:`resolve_agy_model_and_effort` strips a conflicting
  suffix so deep reviews can step up to ``xhigh`` cleanly while normal reviews
  preserve the exact configured slug.
* **Conversation resume.** Session resumption uses ``--conversation <id>``
  rather than ``--resume <id>``.

Which backend a job runs on is decided by
:func:`robothor.engine.coding.codex_runner.resolve_backend`, the one selector
for all three CLIs.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from robothor.engine.coding.runner import (
    _LINE_LIMIT,
    _SESSION_RE,
    _STDERR_TAIL,
    EFFORTS,
    ClaudeCodeError,
    ClaudeInvocation,
    ClaudeResult,
    ProgressEvent,
    _clip,
    _kill_group,
    check_effort,
)

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

__all__ = [
    "AgyStreamParser",
    "build_agy_argv",
    "resolve_agy_binary",
    "resolve_agy_model_and_effort",
    "run_agy",
]

_EFFORT_SUFFIX_RE = re.compile(r"^(?P<base>.+)-(?P<effort>" + "|".join(EFFORTS) + r")$")


def resolve_agy_binary() -> str:
    """The Antigravity CLI to run: ``ROBOTHOR_AGY_BIN``, PATH, then ~/.local/bin/agy."""
    from robothor.settings import get_settings

    configured = str(get_settings().coding.agy_bin or "").strip()
    candidate = configured or "agy"
    found = shutil.which(candidate)
    if found:
        return found
    if not configured:
        local = Path.home() / ".local" / "bin" / "agy"
        if local.is_file() and os.access(local, os.X_OK):
            return str(local)
    raise ClaudeCodeError(
        f"Antigravity CLI not found ({candidate}). Install it for the engine's service "
        "user or set ROBOTHOR_AGY_BIN."
    )


def resolve_agy_model_and_effort(
    model: str | None, effort: str | None
) -> tuple[str | None, str | None]:
    """Resolve ``(--model, --effort)`` for ``agy`` without suffix conflicts.

    ``agy`` rejects ``--model gemini-4-neon-high --effort xhigh`` because the
    slug already encodes ``high``. When the requested effort differs from the
    model's suffix, drop the suffix and let ``--model <base> --effort <effort>``
    select the right variant.
    """
    checked_effort = check_effort(effort)
    clean_model = (model or "").strip() or None
    if not clean_model or not checked_effort:
        return clean_model, checked_effort
    match = _EFFORT_SUFFIX_RE.match(clean_model)
    if match and match.group("effort") != checked_effort:
        return match.group("base"), checked_effort
    return clean_model, checked_effort


def build_agy_argv(inv: ClaudeInvocation, *, sandbox_enabled: bool = True) -> list[str]:
    """The argv for one headless, stream-json ``agy`` call."""
    argv = [
        inv.binary or resolve_agy_binary(),
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
    ]
    if sandbox_enabled:
        argv.append("--sandbox")
    if inv.settings is not None:
        argv += ["--settings", json.dumps(inv.settings, separators=(",", ":"))]
    model, effort = resolve_agy_model_and_effort(inv.model, inv.effort)
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["--effort", effort]
    if inv.json_schema is not None:
        argv += ["--json-schema", json.dumps(inv.json_schema, separators=(",", ":"))]
    if inv.resume_session_id:
        if not _SESSION_RE.match(inv.resume_session_id):
            raise ValueError(f"not a session id: {inv.resume_session_id!r}")
        argv += ["--conversation", inv.resume_session_id]
    return argv


def _summarise_agy_tool_input(raw: Any) -> str:
    if not isinstance(raw, dict):
        return _clip(str(raw))
    for key in (
        "CommandLine",
        "Path",
        "Query",
        "SearchDirectory",
        "Pattern",
        "command",
        "file_path",
        "path",
        "pattern",
    ):
        if raw.get(key):
            return _clip(str(raw[key]))
    return _clip(json.dumps(raw, default=str))


class AgyStreamParser:
    """Turns ``agy --output-format stream-json`` lines into progress events and a ClaudeResult."""

    def __init__(self, *, fallback_model: str | None = None) -> None:
        self.session_id: str | None = None
        self.model: str | None = fallback_model
        self._result: dict[str, Any] | None = None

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

        event_type = data.get("event")
        cid = data.get("conversation_id")
        if isinstance(cid, str) and cid:
            self.session_id = cid

        if event_type == "init":
            init_obj = data.get("init") or {}
            if isinstance(init_obj, dict) and init_obj.get("model"):
                self.model = str(init_obj["model"])
            return [
                ProgressEvent(
                    "init", f"session started ({self.model or 'model?'})", self.session_id
                )
            ]

        events: list[ProgressEvent] = []
        if event_type == "step_update":
            upd = data.get("step_update") or {}
            if not isinstance(upd, dict):
                return []
            upd_cid = upd.get("conversation_id")
            if isinstance(upd_cid, str) and upd_cid:
                self.session_id = upd_cid
            step_type = str(upd.get("step_type") or "")
            state = str(upd.get("state") or "")
            if step_type == "tool":
                tool_name = str(upd.get("tool_name") or "?")
                info = upd.get("tool_info") or {}
                if state == "ACTIVE":
                    params = info.get("parameters") if isinstance(info, dict) else None
                    summary = f"{tool_name}: {_summarise_agy_tool_input(params)}"
                    events.append(ProgressEvent("tool_use", _clip(summary), self.session_id))
                elif state in ("DONE", "ERROR"):
                    err = info.get("error") if isinstance(info, dict) else None
                    if isinstance(err, dict):
                        msg = str(err.get("message") or err.get("type") or "error")
                        events.append(
                            ProgressEvent("tool_result", _clip(f"error: {msg}"), self.session_id)
                        )
                    else:
                        out = str(info.get("output") or "") if isinstance(info, dict) else ""
                        events.append(
                            ProgressEvent("tool_result", _clip(f"ok: {out}"), self.session_id)
                        )
            elif step_type == "agent_response" and state == "DONE":
                delta = str(upd.get("text_delta") or "")
                if delta.strip():
                    events.append(ProgressEvent("text", _clip(delta), self.session_id))
        elif event_type == "result":
            res = data.get("result")
            if isinstance(res, dict):
                self._result = res
                res_cid = res.get("conversation_id")
                if isinstance(res_cid, str) and res_cid:
                    self.session_id = res_cid
                status = str(res.get("status") or "result").lower()
                events.append(ProgressEvent("result", status, self.session_id))
        return events

    def finish(self, *, exit_code: int | None, stderr_tail: str, timed_out: bool) -> ClaudeResult:
        """The call's result — or an error result when no ``result`` line arrived."""
        data = self._result
        if data is None:
            return ClaudeResult(
                session_id=self.session_id,
                is_error=True,
                subtype="no_result",
                result_text="",
                total_cost_usd=0.0,
                num_turns=0,
                exit_code=exit_code,
                timed_out=timed_out,
                stderr_tail=stderr_tail,
                got_result=False,
                model=self.model,
                models_used=[self.model] if self.model else [],
            )

        status = str(data.get("status") or "").upper()
        response = str(data.get("response") or "")
        err_msg = str(data.get("error") or "")
        structured = data.get("structured_output")
        if structured is None and response.strip().startswith("{"):
            with contextlib.suppress(ValueError):
                parsed = json.loads(response)
                if isinstance(parsed, dict):
                    structured = parsed
        denied = list(data.get("denied_actions") or [])
        soft_denied_empty = bool(denied) and not response.strip() and structured is None
        is_error = (
            status != "SUCCESS" or timed_out or exit_code not in (0, None) or soft_denied_empty
        )
        result_text = response or err_msg
        if soft_denied_empty and not result_text:
            result_text = f"tool permission denied in headless mode: {denied}"
        subtype = status.lower() or ("error" if is_error else "success")
        if soft_denied_empty:
            subtype = "permission_denied"
        model = self.model
        return ClaudeResult(
            session_id=str(data.get("conversation_id") or self.session_id or "") or None,
            is_error=is_error,
            subtype=subtype,
            result_text=result_text,
            total_cost_usd=0.0,
            num_turns=int(data.get("num_turns") or 0),
            structured_output=structured,
            permission_denials=denied,
            exit_code=exit_code,
            timed_out=timed_out,
            stderr_tail=stderr_tail,
            model=model,
            models_used=[model] if model else [],
        )


async def run_agy(
    inv: ClaudeInvocation,
    *,
    env: dict[str, str],
    timeout_s: float,
    on_event: Callable[[ProgressEvent], None] | None = None,
    sandbox_enabled: bool = True,
) -> ClaudeResult:
    """Run one headless ``agy`` call to completion, timeout, or cancellation."""
    argv = build_agy_argv(inv, sandbox_enabled=sandbox_enabled)
    resolved_model, _ = resolve_agy_model_and_effort(inv.model, inv.effort)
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
    parser = AgyStreamParser(fallback_model=resolved_model)
    stderr_tail = ""

    prompt_content = inv.prompt
    if inv.append_system_prompt and not inv.resume_session_id:
        prompt_content = f"{inv.append_system_prompt.strip()}\n\n{inv.prompt}"
    stdin_payload = (
        json.dumps({"event": "user", "message": {"content": prompt_content}}) + "\n"
    ).encode()

    def _emit(event: ProgressEvent) -> None:
        if on_event is None:
            return
        try:
            on_event(event)
        except Exception:  # noqa: BLE001 - a status hook must never kill the job
            logger.debug("agy progress hook failed", exc_info=True)

    async def _feed_stdin() -> None:
        assert proc.stdin is not None
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            proc.stdin.write(stdin_payload)
            await proc.stdin.drain()
        with contextlib.suppress(Exception):
            proc.stdin.close()

    async def _read_stdout() -> None:
        assert proc.stdout is not None
        while True:
            try:
                raw = await proc.stdout.readline()
            except ValueError:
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
        logger.warning("agy timed out after %ss in %s; killing", timeout_s, inv.cwd)
        await _kill_group(proc)
    except asyncio.CancelledError:
        await _kill_group(proc)
        raise
    else:
        await _kill_group(proc)

    return parser.finish(exit_code=proc.returncode, stderr_tail=stderr_tail, timed_out=timed_out)
