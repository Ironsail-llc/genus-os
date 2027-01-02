"""What one LLM attempt did, and where that evidence is kept.

Two things the retry loop used to throw away (DIAG 2026-09-13):

**§4.4 — the evidence.** ``llm_client`` raised ``EmptyCompletionError`` and
discarded the response without reading ``usage`` or ``finish_reason``, and the
runner recorded ONE ``agent_run_steps`` row per ``_do_llm_call`` built from the
FINAL successful response — so ``duration_ms`` silently covered every failed
attempt and every backoff, and a failed attempt had no row at all. Measured
consequence: ``zero_out = 0`` on every day of a week in which the engine
re-rolled ~50 empty completions a day. The failure the fleet hit 50x/day was
not describable from the database.

**§4.1 — the distinction.** A response with blank ``content`` but reasoning on
it is a thinking model that spent its budget before the answer started. It is
not a provider empty, and an identical re-roll truncates identically. The
fields are the ones ``reasoning_replay.REASONING_FIELDS`` already defines.

The sink is a ContextVar rather than a parameter threaded through the call
chain: ``_call_llm`` and ``_call_llm_streaming`` are both awaited inside the
runner's own task, and an attempt record is diagnostics — it must never change
a signature that a provider failure has to survive.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from robothor.engine.reasoning_replay import REASONING_FIELDS

if TYPE_CHECKING:
    from robothor.engine.session import AgentSession

logger = logging.getLogger(__name__)

#: Outcome names. They are written verbatim into ``agent_run_steps`` on a
#: failed attempt, so they are greppable and must not be reworded casually.
OUTCOME_SUCCESS: Final = "success"
OUTCOME_EMPTY: Final = "empty"
OUTCOME_REASONING_ONLY: Final = "reasoning_only"
#: A reasoning-only reply the SAME model was immediately re-asked about, and
#: which therefore cost latency and nothing else. Named apart from
#: ``reasoning_only`` (which advanced the chain) because every consumer that
#: asks "did this run go wrong?" must be able to tell a self-heal from a
#: failure without parsing prose.
OUTCOME_REASONING_ONLY_RETRY: Final = "reasoning_only_retry"
OUTCOME_TIMEOUT: Final = "timeout"
#: The run was cancelled while this attempt was in flight — its own deadline,
#: the stall watchdog, or an operator. Not a provider failure, but the tokens
#: and the wall clock were spent all the same.
OUTCOME_CANCELLED: Final = "cancelled"
#: The conversation did not fit the model's window. Its own outcome because
#: the providers dress it as a 500 (Ollama) or a 400 (OpenAI), so a run that
#: died of length looked, in every row it left behind, like a provider outage
#: — and was retried like one, five times, against bytes that could not fit.
OUTCOME_CONTEXT_OVERFLOW: Final = "context_overflow"
OUTCOME_ERROR: Final = "error"

REASONING_ONLY_NUDGE: Final = (
    "Your previous reply contained reasoning but no answer and no tool call. "
    "Think briefly, then reply with the answer itself (or the tool call) this time."
)

#: A run that recorded an unbounded number of attempts would be a second
#: outage. One chain, its retries and its key rotations cannot reach this.
_MAX_RECORDED_ATTEMPTS: Final = 32


@dataclass(frozen=True)
class CompletionShape:
    """What a provider actually returned, in the fields the loop must judge.

    ``parsed`` is False for any response shape we do not recognise. Every
    verdict below is gated on it, so an unfamiliar shape can never drive a
    retry loop — the same rule ``_is_empty_completion`` has held since
    2026-08-22.
    """

    parsed: bool = False
    finish_reason: str | None = None
    content_present: bool = False
    tool_calls_present: bool = False
    reasoning_present: bool = False
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    #: Prompt tokens served from the provider's cache, where it reports them.
    cached_tokens: int | None = None
    #: Prompt usage is estimated by the provider or by the engine.
    estimated: bool = False

    @property
    def no_answer(self) -> bool:
        """Neither text nor a tool call: this turn produced nothing usable."""
        return self.parsed and not self.content_present and not self.tool_calls_present

    @property
    def reasoning_only(self) -> bool:
        """No answer, but the model did reason — §4.1's population."""
        return self.no_answer and self.reasoning_present

    @property
    def empty(self) -> bool:
        """No answer and no reasoning: a real provider empty."""
        return self.no_answer and not self.reasoning_present

    @property
    def outcome(self) -> str:
        if not self.no_answer:
            return OUTCOME_SUCCESS
        return OUTCOME_REASONING_ONLY if self.reasoning_present else OUTCOME_EMPTY

    def describe(self) -> str:
        """The string an operator greps at 02:00."""
        return (
            f"finish_reason={self.finish_reason}, "
            f"output_tokens={self.output_tokens}, "
            f"reasoning_tokens={self.reasoning_tokens}, "
            f"reasoning_present={self.reasoning_present}"
        )


def _reasoning_present(message: Any) -> bool:
    return any(getattr(message, field, None) for field in REASONING_FIELDS)


def _int_or_none(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def usage_is_estimated(result: Any) -> bool:
    """Read explicit estimate metadata on ordinary responses and stream chunks."""
    if getattr(result, "usage_estimated", None) is True:
        return True
    if getattr(getattr(result, "usage", None), "usage_estimated", None) is True:
        return True
    for extras in (getattr(result, "model_extra", None), getattr(result, "_hidden_params", None)):
        if not isinstance(extras, dict):
            continue
        if extras.get("usage_estimated") is True:
            return True
        if any(
            isinstance(value, dict) and value.get("usage_estimated") is True
            for value in list(extras.values())[:32]
        ):
            return True
    return False


def describe_completion(result: Any) -> CompletionShape:
    """Read the fields the response carries. Never raises."""
    try:
        choice = result.choices[0]
        message = choice.message
        parsed = True
    except (AttributeError, IndexError, TypeError):
        # A provider can report usage even when it returns no usable choice.
        # Keep the usage without classifying an unfamiliar shape as empty.
        choice = message = None
        parsed = False

    content = getattr(message, "content", None)
    content_present = bool(content.strip()) if isinstance(content, str) else content is not None
    usage = getattr(result, "usage", None)
    details = getattr(usage, "completion_tokens_details", None)
    missing_provider_usage = getattr(result, "usage_missing", False) is True
    return CompletionShape(
        parsed=parsed,
        finish_reason=getattr(choice, "finish_reason", None),
        content_present=content_present,
        tool_calls_present=bool(getattr(message, "tool_calls", None)),
        reasoning_present=_reasoning_present(message),
        input_tokens=_int_or_none(getattr(usage, "prompt_tokens", None)),
        output_tokens=(
            None
            if missing_provider_usage
            else _int_or_none(getattr(usage, "completion_tokens", None))
        ),
        reasoning_tokens=(
            None
            if missing_provider_usage
            else _int_or_none(getattr(details, "reasoning_tokens", None))
        ),
        cached_tokens=None if missing_provider_usage else _cached_tokens(usage),
        estimated=usage_is_estimated(result),
    )


def estimate_missing_usage(rebuilt: Any, chunks: list[Any], messages: list[dict[str, Any]]) -> Any:
    """``rebuilt`` with an estimated input count when no chunk carried usage.

    A stream is asked for its usage, but a provider that does not report it
    leaves the rebuilt response with input 0 (and output counted from the
    text). The engine's own estimate replaces the zero, and the response is
    marked so the ``event=llm_call`` line says ``estimated=true`` and the
    synthetic output and cache counts are not reported as provider-measured.
    Never raises.
    """
    try:
        if rebuilt is None:
            return rebuilt
        if any(usage_is_estimated(chunk) for chunk in chunks):
            setattr(rebuilt, "usage_estimated", True)  # noqa: B010 - response extension
        if any(getattr(chunk, "usage", None) for chunk in chunks):
            return rebuilt
        from robothor.engine.context import estimate_tokens

        usage = getattr(rebuilt, "usage", None)
        if usage is not None:
            usage.prompt_tokens = estimate_tokens(messages)
            usage.total_tokens = usage.prompt_tokens + (usage.completion_tokens or 0)
            setattr(rebuilt, "usage_estimated", True)  # noqa: B010 - not on litellm's type
            setattr(rebuilt, "usage_missing", True)  # noqa: B010 - no chunk carried usage
    except Exception:  # noqa: BLE001 - accounting must never fail the call
        logger.debug("usage estimate failed", exc_info=True)
    return rebuilt


def _cached_tokens(usage: Any) -> int | None:
    """Cache-read prompt tokens: OpenAI-style details, or Anthropic-style usage."""
    details = getattr(usage, "prompt_tokens_details", None)
    detail = getattr(details, "cached_tokens", None)
    direct = getattr(usage, "cache_read_input_tokens", None)
    if detail is not None and direct is not None and _int_or_none(detail) != _int_or_none(direct):
        return None
    return _int_or_none(detail if detail is not None else direct)


@dataclass(frozen=True)
class LLMAttempt:
    """One provider call: what it cost and how it ended."""

    model: str
    outcome: str
    duration_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    input_tokens_estimated: bool = False
    finish_reason: str | None = None
    detail: str | None = None

    @property
    def failed(self) -> bool:
        return self.outcome != OUTCOME_SUCCESS

    def error_message(self) -> str | None:
        """The ``agent_run_steps.error_message`` text for a failed attempt."""
        if not self.failed:
            return None
        return f"{self.outcome}: {self.detail}" if self.detail else self.outcome


_attempts: ContextVar[list[LLMAttempt] | None] = ContextVar("llm_attempts", default=None)


def begin_attempts() -> None:
    """Arm the per-call sink. Any previous, unclaimed sink is dropped."""
    _attempts.set([])


def attempts_recorded() -> int | None:
    """How many attempts the armed sink holds, or None when none is armed.

    Read-only, and deliberately NOT ``begin_attempts``: a caller that wants to
    know whether a provider was actually dialled must not re-arm the sink its
    caller is filling. ``last_resort`` uses it to tell "the model was called
    and could not answer" from "the model was never called", which are the two
    sentences an operator acts on differently.
    """
    sink = _attempts.get()
    return None if sink is None else len(sink)


def take_attempts() -> list[LLMAttempt]:
    """Claim the recorded attempts and disarm the sink."""
    recorded = _attempts.get() or []
    _attempts.set(None)
    return list(recorded)


def record_attempt(attempt: LLMAttempt) -> None:
    """Record one attempt, if a caller armed the sink."""
    sink = _attempts.get()
    if sink is None or len(sink) >= _MAX_RECORDED_ATTEMPTS:
        return
    sink.append(attempt)


def note_outcome(
    model: str,
    started: float,
    *,
    shape: CompletionShape | None = None,
    error: BaseException | None = None,
    self_healed: bool = False,
) -> None:
    """Record the attempt that just finished. Diagnostics only — never raises.

    ``self_healed`` marks a reasoning-only reply the caller is about to re-ask
    on the same model, so the row says ``reasoning_only_retry`` rather than
    ``reasoning_only``.
    """
    duration_ms = max(0, int((time.monotonic() - started) * 1000))
    _log_call(model, duration_ms, shape=shape, error=error, self_healed=self_healed)
    if error is not None:
        record_attempt(
            LLMAttempt(
                model=model,
                outcome=classify_error(error),
                duration_ms=duration_ms,
                detail=f"{type(error).__name__}: {error}"[:300],
            )
        )
        return
    shape = shape if shape is not None else CompletionShape()
    outcome = OUTCOME_REASONING_ONLY_RETRY if self_healed else shape.outcome
    record_attempt(
        LLMAttempt(
            model=model,
            outcome=outcome,
            duration_ms=duration_ms,
            input_tokens=shape.input_tokens,
            output_tokens=shape.output_tokens,
            cached_tokens=shape.cached_tokens,
            input_tokens_estimated=shape.estimated,
            finish_reason=shape.finish_reason,
            detail=None if outcome == OUTCOME_SUCCESS else shape.describe(),
        )
    )


def classify_error(error: BaseException) -> str:
    """The failure class an operator sorts by."""
    # First: CancelledError is a BaseException, not an Exception, so it reaches
    # here only from the call site that catches it deliberately.
    if isinstance(error, asyncio.CancelledError):
        return OUTCOME_CANCELLED
    if isinstance(error, TimeoutError):
        return OUTCOME_TIMEOUT
    # Before the status: an overflow arrives WITH one (500 from Ollama, 400
    # from OpenAI), so reading the status first files it as a provider fault
    # and the row that would have named the real cause never exists.
    from robothor.engine.context_fit import is_context_overflow

    if is_context_overflow(error):
        return OUTCOME_CONTEXT_OVERFLOW
    status = getattr(error, "status_code", None)
    return f"{OUTCOME_ERROR}_{status}" if status else OUTCOME_ERROR


def is_attempt_step(step: Any) -> bool:
    """True for a failed-attempt row, in either a RunStep or a database row.

    The invariant every consumer rests on: ``AgentSession.record_llm_call``
    never sets ``error_message``, so an ``llm_call`` step that carries one was
    written by ``record_llm_attempt`` and is telemetry about a retry — not a
    step of the agent's work, not a turn, and NOT a run error. Counting these
    as errors would hand the verifier and the goal judge a failure on the very
    path this module exists to make visible (hostile review of #531, C1/I1).
    """
    if isinstance(step, dict):
        step_type: Any = step.get("step_type")
        error_message = step.get("error_message")
    else:
        step_type = getattr(step, "step_type", None)
        error_message = getattr(step, "error_message", None)
    return str(getattr(step_type, "value", step_type)) == "llm_call" and bool(error_message)


def record_attempt_steps(session: AgentSession, attempts: list[LLMAttempt]) -> int:
    """Write one ``agent_run_steps`` row per FAILED attempt.

    The successful attempt keeps the existing row the caller writes with the
    assistant turn on it; only the failures were missing. Returns the duration
    of the successful attempt, or 0 when there was none — the caller uses it so
    the success row's ``duration_ms`` stops covering the retries (DIAG §2.2).
    """
    success_ms = 0
    for attempt in attempts:
        if not attempt.failed:
            success_ms = attempt.duration_ms
            continue
        try:
            session.record_llm_attempt(
                model=attempt.model,
                duration_ms=attempt.duration_ms,
                input_tokens=attempt.input_tokens,
                output_tokens=attempt.output_tokens,
                cache_read_tokens=attempt.cached_tokens,
                input_tokens_estimated=attempt.input_tokens_estimated,
                error_message=attempt.error_message(),
            )
        except Exception as e:  # noqa: BLE001 - telemetry must not fail a run
            logger.debug("could not record a failed LLM attempt: %s", e)
    return success_ms


# ─── one log line per attempt ──────────────────────────────────────────

#: Who the current dispatch is for, and how far through its chain it is. Set
#: by ``LLMClient._do_llm_call`` for the length of one dispatch.
_call_log: ContextVar[dict[str, Any] | None] = ContextVar("llm_call_log", default=None)
_line_logger = logging.getLogger("robothor.engine.llm_calls")


def begin_call_log(
    *, agent_id: str, run_id: str, streamed: bool, tenant_id: str = "", trace_id: str = ""
) -> Token[dict[str, Any] | None]:
    """Name the agent, run, tenant and trace on every ``event=llm_call`` line
    until :func:`end_call_log`. An empty tenant or trace is left off the line.
    """
    return _call_log.set(
        {
            "agent": agent_id,
            "run_id": run_id,
            "streamed": streamed,
            "attempt": 0,
            "models": [],
            "scope": {"tenant_id": tenant_id, "trace_id": trace_id},
        }
    )


def end_call_log(token: Token[dict[str, Any] | None]) -> None:
    _call_log.reset(token)


def _log_call(
    model: str,
    duration_ms: int,
    *,
    shape: CompletionShape | None,
    error: BaseException | None,
    self_healed: bool,
) -> None:
    """``event=llm_call`` for the attempt that just finished. Never raises.

    No prompt or reply text: model, tokens, latency, position and outcome only.
    """
    try:
        from robothor.engine.log_fields import kv_line, scope_fields

        scope = _call_log.get()
        attempt: Any = "-"
        fallback: Any = "-"
        if scope is not None:
            scope["attempt"] += 1
            if model not in scope["models"]:
                scope["models"].append(model)
            attempt = scope["attempt"]
            fallback = scope["models"].index(model)
        fields: dict[str, Any] = {
            "agent": scope["agent"] if scope else "",
            "run_id": scope["run_id"] if scope else "",
            "model": model,
        }
        if error is not None:
            fields["outcome"] = classify_error(error)
            fields["error_type"] = type(error).__name__
        else:
            shape = shape if shape is not None else CompletionShape()
            fields["outcome"] = OUTCOME_REASONING_ONLY_RETRY if self_healed else shape.outcome
            if shape.input_tokens is not None:
                fields["input_tokens"] = shape.input_tokens
            if shape.output_tokens is not None:
                fields["output_tokens"] = shape.output_tokens
            if shape.cached_tokens is not None:
                fields["cached_tokens"] = shape.cached_tokens
            fields["finish_reason"] = shape.finish_reason
            if shape.estimated:
                fields["estimated"] = True
        fields["latency_ms"] = duration_ms
        fields["streamed"] = bool(scope["streamed"]) if scope else "-"
        fields["attempt"] = attempt
        fields["fallback"] = fallback
        fields.update(scope_fields(**scope["scope"]) if scope else {})
        level = logging.INFO if fields["outcome"] == OUTCOME_SUCCESS else logging.WARNING
        _line_logger.log(level, "%s", kv_line("llm_call", **fields))
    except Exception:  # noqa: BLE001 — diagnostics never break a call
        logger.debug("llm_call log line failed", exc_info=True)
