"""
Agent Session — per-run message state and step recording.

Manages the conversation history for a single agent run:
- Tracks system prompt, user message, and all LLM/tool exchanges
- Records each step to the tracking DAL
- Accumulates token counts and cost
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
import uuid
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from robothor.assistant.privacy import is_private_run
from robothor.constants import DEFAULT_TENANT
from robothor.engine.deliverable_contract import task_text_for_column
from robothor.engine.memory_delivery import compact_memory_results
from robothor.engine.models import AgentRun, RunStatus, RunStep, StepType, TriggerType
from robothor.engine.reasoning_replay import PRODUCER_MODEL_KEY, REASONING_FIELDS
from robothor.engine.untrusted import neutralise_boundary
from robothor.engine.wrapped_call import explicit_arguments, inner_call

if TYPE_CHECKING:
    from robothor.engine.todolist import TodoList
    from robothor.identity import IdentityContext

logger = logging.getLogger(__name__)


#: How much of one assistant turn's content is kept.
#:
#: This MUST stay below ``tracking.MAX_TOOL_OUTPUT_CHARS``. The step writer
#: replaces any oversized ``tool_output`` wholesale with
#: ``{_truncated, total_chars, content}``, which drops ``role`` and
#: ``tool_calls`` — the two fields that make a turn a reasoning chain — and
#: leaves a flat string. Capping above the writer's cap yields a feature that
#: passes its own unit tests and stores nothing usable.
#: ``test_turn_cap_is_below_the_step_writer_cap`` pins the relationship.
ASSISTANT_TURN_MAX_CHARS = 2500

#: Budget for the whole serialised turn, with headroom under the writer's cap
#: for ``role``, ``tool_calls`` and JSON punctuation.
_ASSISTANT_TURN_MAX_SERIALISED = 3500

#: Keys the shrink loop in ``_capped_turn`` cannot trim, so they are dropped
#: instead: an unbounded reasoning blob would otherwise spend the whole budget
#: and evict the turn's tool calls. See robothor/engine/reasoning_replay.py.
_NOT_PERSISTED_ON_A_TURN: frozenset[str] = frozenset({*REASONING_FIELDS, PRODUCER_MODEL_KEY})


def _recording_assistant_turns() -> bool:
    """Whether to persist assistant turns onto the step row.

    Read per call rather than at import so an operator can turn it on for a
    debugging window without restarting the engine.

    Off by default, and deliberately not a platform default: a turn contains
    whatever the agent was reasoning about, which on a real instance is the
    operator's mail and CRM. Storing that is the operator's decision.
    """
    return os.environ.get("ROBOTHOR_RECORD_ASSISTANT_TURNS", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def _capped_turn(message: dict[str, Any]) -> dict[str, Any]:
    """A bounded, detached copy of an assistant turn, safe to persist.

    Detached because the caller keeps mutating the live message as the
    conversation continues; handing that object to the DB writer would
    persist whatever it later became. Truncation is marked rather than
    silent — an unmarked cut reads as the model having stopped early, which
    is exactly the wrong conclusion when diagnosing a run.

    Sized to survive the step writer intact: see ``ASSISTANT_TURN_MAX_CHARS``.

    The provider's reasoning fields and the ``_model`` tag are dropped rather
    than persisted: the shrink loop below can only trim ``content`` and tool
    arguments, so an unbounded reasoning blob would push the whole turn past
    the writer's cap and take the tool calls with it. The turn is stored to
    explain the run, and the reasoning it explains is already in ``content``.
    """
    # Belt to `record_llm_call`'s braces: this is the last thing between an
    # assistant turn and a database row, and a caller that reaches it by
    # another path must not write a credential into `agent_run_steps`.
    from robothor.secrets.redaction import redact_assistant_turn

    message = redact_assistant_turn(message)
    turn: dict[str, Any] = {
        key: deepcopy(value)
        for key, value in message.items()
        if key not in _NOT_PERSISTED_ON_A_TURN
    }

    content = turn.get("content")
    if content is not None and not isinstance(content, str):
        # Block-style content (thinking + text). Serialise so one budget
        # covers both shapes.
        content = json.dumps(content, default=str)
        turn["content"] = content

    if isinstance(content, str) and len(content) > ASSISTANT_TURN_MAX_CHARS:
        turn["content"] = content[:ASSISTANT_TURN_MAX_CHARS] + "… [truncated]"
        turn["truncated"] = True

    # Structure beats content: if the turn is still too large for the writer,
    # keep shrinking the content so `role` and `tool_calls` survive.
    for _ in range(8):
        if len(json.dumps(turn, default=str)) <= _ASSISTANT_TURN_MAX_SERIALISED:
            break
        body = turn.get("content")
        if isinstance(body, str) and body:
            turn["content"] = body[: max(1, len(body) // 2)] + "… [truncated]"
            turn["truncated"] = True
            continue
        # Content is already minimal and it is the tool-call arguments that
        # are oversized. Trim those rather than let the writer flatten it.
        calls = turn.get("tool_calls")
        if isinstance(calls, list) and calls:
            for call in calls:
                fn = call.get("function") if isinstance(call, dict) else None
                if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                    args = fn["arguments"]
                    fn["arguments"] = args[: max(1, len(args) // 2)] + "… [truncated]"
            turn["truncated"] = True
            continue
        break

    return turn


def _render_history_for_llm(msg: dict[str, Any]) -> dict[str, Any]:
    """Strip channel-bus metadata and re-label fleet surfaces before the
    message reaches the LLM. Keeps only role + content on the wire.

    When a non-main fleet agent's output was dual-written into main's
    session, the JSONB carries ``author_agent_id`` and ``origin=channel_bus``.
    To help main tell its own prior turns apart from a peer agent's report,
    we prefix the rendered content with ``[@agent-id] ``. User turns that
    replied to a surfaced message already carry the quote inline, so they
    are passed through verbatim.
    """
    from robothor.secrets.redaction import redact

    role = msg.get("role", "")
    content = msg.get("content", "")
    author = msg.get("author_agent_id")
    if role == "assistant" and author and author != "main":
        display = msg.get("author_display_name") or author
        content = f"[@{display}] {content}"
    # Redacted on the way OUT to the provider, not on the way in. The turn in
    # which the operator pastes a credential has to carry it — an assistant
    # that cannot read the token cannot store it — but every turn after that
    # replays the same message, and a token that is already in the vault has no
    # business being re-sent for the life of the session. `chat.append_turn`
    # redacts at the source; this is the backstop for a history row written by
    # an earlier release or a path that bypassed it.
    if isinstance(content, str) and content:
        content = redact(content)
    return {"role": role, "content": content}


def _effective_tool(tool_name: str, tool_input: Any) -> str:
    """The tool a call reaches: ``tool_call`` is judged by the tool it wraps."""
    if tool_name.strip() == "tool_call" and isinstance(tool_input, dict):
        return str(tool_input.get("name") or "").strip()
    return tool_name.strip()


# Role for engine-injected context (plan, scratchpad, budget warnings, etc.)
# LiteLLM translates "developer" → "system" for non-OpenAI providers.
ENGINE_CONTEXT_ROLE = "developer"

# Tools whose output contains untrusted external content — tagged for defense in depth
EXTERNAL_DATA_TOOLS: frozenset[str] = frozenset(
    {
        "web_fetch",
        "web_render",
        "web_search",
        "search_memory",
        "get_chat_file",
        "get_entity",
        "get_conversation",
        "list_messages",
        # n8n monitor snapshot: error text, workflow names and tags come from
        # the operator's automations and whatever systems they call.
        "n8n_list_workflows",
        "n8n_recent_failures",
        # Workspaces: messages, edition titles, summaries and suggestions were
        # written by other people and by earlier agent runs.
        "room_read",
        "room_list",
        # Datadog: log lines, attributes, span resources and monitor names
        # carry what customers and staff typed.
        "datadog_logs_search",
        "datadog_logs_aggregate",
        "datadog_spans_search",
        "datadog_trace_get",
        "datadog_monitors_list",
        "datadog_metrics_query",
        # A child company's own tools, through the bridge: their catalogue
        # text and results come from that company's plugins and systems.
        "org_tools",
        "org_tool_read",
        "org_tool_write",
        # A person's own apps: descriptions and answers are the app's.
        "list_my_apps",
        "use_my_app",
        # Remote GitHub repository contents and search snippets: controlled by
        # repository authors and treated as untrusted external content.
        "github_search_code",
        "github_read_file",
    }
)

#: Tools whose result IS a secret the model must read. Their result reaches
#: the model unchanged and is still masked wherever it is stored (the step
#: row, effects, checkpoints, the live stream). Empty on purpose: ``vault_get``
#: and ``vault_test`` return a fingerprint, never a value, and the internals
#: that do read values (``vault.export_env``) are not tools the model calls.
SECRET_RESULT_TOOLS: frozenset[str] = frozenset()

#: Appended to the system prompt ONLY on a run where the owner has delegated
#: execution enabled and a live standing grant names this agent. Parked at
#: module scope so the wording is one grep away and its condition is visible
#: next to it, not buried mid-method where it acquired an audience of every
#: browser-capable agent on every instance.
AUTONOMY_BROWSER_PROMPT = (
    "\n\nFor account creation, applications and purchases, inspect browser(action='autonomy', "
    "request={'kind':'status'}). An active standing grant is prior explicit authorization "
    "for its covered actions; do not ask for it again or impose a blanket stop before submission. "
    "Use the reference-only broker for credentials and payments. Complete and verify authorized "
    "work; preserve uncertain submissions for reconciliation. Missing data, unsupported verification "
    "and absent authority are distinct conditions, not reasons to claim all forms are impossible."
)


class AgentSession:
    """Per-run state manager for an agent execution."""

    readonly_mode: bool = False
    pending_goal_report: str | None = None
    pending_goal_report_tool: str = "report_pursuit_goal"
    goal_report_complete: bool = False
    #: Whether a steer joined this run that may not be from the person whose
    #: message started it. Read by ``operator_access``.
    steered_by_others: bool = False
    #: The run's trace id, set when its TraceContext is created; "" untraced.
    #: Named on the run's ``event=`` log lines.
    trace_id: str = ""

    def __init__(
        self,
        agent_id: str,
        trigger_type: TriggerType = TriggerType.MANUAL,
        trigger_detail: str | None = None,
        tenant_id: str = DEFAULT_TENANT,
        correlation_id: str | None = None,
        tool_offload_threshold: int = 0,
    ) -> None:
        self.run = AgentRun(
            id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            agent_id=agent_id,
            trigger_type=trigger_type,
            trigger_detail=trigger_detail,
            correlation_id=correlation_id or str(uuid.uuid4()),
            status=RunStatus.PENDING,
        )
        self.messages: list[dict[str, Any]] = []
        self.response_format: str = "text"
        self.provider_order: dict[str, list[str]] = {}
        # Unified identity context (robothor.identity) for the human on the
        # other end of this run — set by AgentRunner.execute() after
        # precedence resolution (explicit kwarg / webchat resolve / legacy
        # Telegram parse / inherited SpawnContext). None for non-interactive
        # (cron/service) runs. Read by _run_loop to carry onto a fresh
        # SpawnContext for any children this run spawns.
        self.identity: IdentityContext | None = None
        # The text the person TYPED this turn, set by the channel: no reply
        # quote, no attachment text, no forwarded block. Credential intake
        # reads only this; the assembled turn is ``originating_message``.
        self.typed_message: str = ""
        self._step_counter = 0
        self._start_time: float | None = None
        self._tool_offload_threshold = tool_offload_threshold
        self._last_offload_path: str | None = None  # set by _offload_tool_result
        # Every path this session has offloaded. read_file of one of these must
        # NEVER be re-offloaded: the stub tells the agent to read it back, and
        # re-offloading the read produced an infinite stub-chasing loop — the
        # bug that kept this whole mechanism disabled.
        self._offloaded_paths: set[str] = set()
        self._step_costs: list[float] = []
        self.todo_list: TodoList | None = None
        # Per-run repeat-call state (robothor/engine/repeat_guard.py), created
        # on the first guarded tool call. It lives on the session because it is
        # scoped to exactly one run and because deciding whether an earlier
        # result is still visible to the model means reading `messages`.
        self.repeat_guard: Any = None
        # The run's step-efficiency rung, resolved once and cached here. The
        # flag goes through the DB-backed store (5s TTL, a synchronous read on
        # a miss), and `exec` — 41 calls in the profiled run — must not pay for
        # that per call on the event loop. See run_pacing.mode_for_run.
        self.step_efficiency_mode: str | None = None
        # ── Upgrade-plan session state (Phase 0 foundation) ────────────
        # Counters and slots that Rip 1 (background-review fork),
        # Rip 9 (interrupt/steer), and Rip 10 (trajectory capture)
        # all read or write. Promoted here so the runner can stay
        # ignorant of which rips are enabled; the hooks read them
        # off the session directly.
        self._iters_since_skill: int = 0
        self._turns_since_memory: int = 0
        self._user_turn_count: int = 0
        self._cached_system_prompt: str | None = None
        self._pending_steer: str | None = None
        self._interrupt_requested: bool = False
        self._interrupt_message: str | None = None
        # Set once the runner has honored an interrupt and halted the loop, so
        # execute() finalizes the run as CANCELLED (not COMPLETED) and skips the
        # verifier.
        self._interrupted: bool = False
        self._interrupt_note: str | None = None
        # Chat messages sent while this run works (live_inbox.py). The channel
        # owns the inbox; the loop drains it at its safe points.
        self.live_inbox: Any = None
        # The chat conversation this run answers (live_control.py); None otherwise.
        self.conversation_key: str | None = None
        # Where the steers this run absorbs are recorded for its channel.
        self.steers_taken: list[str] | None = None
        self.late_extensions: int = 0

    @property
    def run_id(self) -> str:
        return self.run.id

    # ── Rip 9: interrupt / steer APIs ──────────────────────────────
    # Used by external callers (Telegram bot, future web UI) to
    # influence a live run without killing it. The runner checks
    # ``_interrupt_requested`` at every iteration boundary; if set,
    # it drains ``_interrupt_message`` into the next turn's input
    # and clears the flag. ``steer`` adds a system-tagged nudge for
    # the next turn without halting the current one.

    def interrupt(self, message: str | None = None) -> None:
        """Request that the runner halt this session at the next safe checkpoint.

        ``message``, if provided, is surfaced to the agent on the
        next turn (so the operator can redirect rather than just
        kill). Idempotent — calling twice with new messages updates
        ``_interrupt_message`` and keeps the flag set.
        """
        self._interrupt_requested = True
        self._interrupt_message = message

    def steer(self, text: str, *, by_sender: bool = False) -> None:
        """Inject a single steering message into the next iteration.

        Unlike :meth:`interrupt`, steer never halts the run — it
        adds a system-tagged message that the runner drains before
        the next API call so the agent sees ("here's an update mid-
        thought, adjust") in-context.

        ``by_sender``: the caller knows the text is from the person whose
        message started this run. A steer nobody vouches for marks the run
        ``steered_by_others``.
        """
        if not text:
            return
        if not by_sender:
            self.steered_by_others = True
        from robothor.engine.chat_backstop import protect_if_human_chat

        # The backstop a follow-up gets: a person's steer is text they just
        # typed, and from here it reaches the model, the task context and the
        # steer step.
        text = protect_if_human_chat(text, self.run.trigger_type)
        # If a prior steer is still pending, concatenate so we don't
        # lose the operator's earlier guidance.
        if self._pending_steer:
            self._pending_steer = f"{self._pending_steer}\n\n{text}"
        else:
            self._pending_steer = text

    def consume_pending_steer(self) -> str | None:
        """Pop and return any pending steer text, or ``None`` if none."""
        text, self._pending_steer = self._pending_steer, None
        if text:
            from robothor.engine.task_context import record_steering

            record_steering(self.messages, text)
        return text

    @property
    def has_pending_control(self) -> bool:
        """A final tool report must not discard steering or an interruption."""
        return (
            bool(self._pending_steer)
            or self._interrupt_requested
            or bool(self.live_inbox is not None and len(self.live_inbox))
        )

    def consume_interrupt(self) -> str | None:
        """Pop and return the pending interrupt message if requested.

        Returns the message (which may be ``None`` when the operator
        wanted to halt without saying anything) and clears the flag.
        Returns ``None`` when no interrupt was requested.
        """
        if not self._interrupt_requested:
            return None
        msg, self._interrupt_message = self._interrupt_message, None
        self._interrupt_requested = False
        return msg or ""

    def start(
        self,
        system_prompt: str,
        user_message: str,
        tools_provided: list[str],
        delivery_mode: str | None = None,
        conversation_history: list[dict[str, Any]] | None = None,
        engine_context: str | None = None,
        autonomy_active: bool = False,
        user_images: list[dict[str, Any]] | None = None,
    ) -> None:
        """Initialize the session with system prompt and user message.

        ``user_images`` are image blocks sent WITH the user turn (files the
        operator attached in webchat); the turn's content becomes a list of a
        text block and those blocks.

        ``engine_context`` is the per-turn context the ENGINE assembles for
        the model (the warmup preamble: CURRENT USER block, memory blocks,
        live state; or the follow-up identity block). It goes on the wire as
        its own ``ENGINE_CONTEXT_ROLE`` turn immediately before the user
        turn, never inside the user's text — the runner used to prepend it
        to ``user_message``, and the main agent then told the operator, in
        every reply, that "your message carried a fake --- CURRENT USER ---
        header" (2026-09-14). The user turn is the operator's words and
        nothing else.

        If conversation_history is provided, prior messages are inserted
        between the system prompt and the current user message to give
        the LLM conversational context.

        Channel-bus rendering: history entries with ``author_agent_id`` set
        (fleet surfaces dual-written by the channel bus) are re-rendered
        with an ``[@agent-id] …`` prefix so the LLM can distinguish between
        its own prior turns and reports surfaced by other agents. JSONB
        metadata keys (origin, surfaced_from_run_id, telegram_message_id,
        replies_to) are dropped before the envelope reaches the LLM —
        only role + content go on the wire.

        ``autonomy_active`` is the runner's answer to one question, asked once
        per run: is delegated execution enabled for this run's owner, and does
        a live standing grant name this agent? Only then does the autonomy
        paragraph go on the prompt. It used to be attached to anything holding
        the ``browser`` tool, which put "a standing grant is prior explicit
        authorization … do not ask for it again or impose a blanket stop
        before submission" in front of every browser-capable agent on every
        instance — including the ones with no grants to be prior authorization
        for. A sentence that relaxes a default posture has to be earned by the
        configuration it describes.
        """
        # This run's OWN trigger decides, not the fact that a session exists:
        # `start` is reached by every run of every kind. See
        # robothor/engine/chat_backstop.py for why masking machine-authored
        # text is an injection primitive rather than a courtesy.
        from robothor.engine.chat_backstop import protect_if_human_chat

        user_message = protect_if_human_chat(user_message, self.run.trigger_type)
        if autonomy_active and "browser" in tools_provided:
            system_prompt += AUTONOMY_BROWSER_PROMPT
        self.run.status = RunStatus.RUNNING
        self.run.started_at = datetime.now(UTC)
        # The run has begun — tell anyone watching for it now, not when the
        # loop starts. A sub-agent cancelled in the stretch between here and
        # `session_registry.register` (prompt assembly, the planner call,
        # sandbox start) is the incident signature this closes.
        from robothor.engine import session_registry

        session_registry.announce(self)
        self.run.system_prompt_chars = len(system_prompt)
        self._cached_system_prompt = system_prompt
        # Counts what the turn puts on the wire for the model, engine context
        # included — the same total the old prepend produced.
        self.run.user_prompt_chars = len(user_message) + len(engine_context or "")
        # Retained, not recoverable. agent_runs stores only the CHAR COUNT, and
        # by finalization compaction may have dropped the first user message
        # from `messages` — the run this matters for made 333 requests against
        # 3.4M input tokens. The deliverable contract reads its requirement
        # from this wording, so it has to survive the whole run.
        self.originating_message = user_message
        # And persisted, because `originating_message` dies with the process.
        # `run_finalizer` runs after the loop and a resumed run is a different
        # session entirely, so the only copy that survives to the verdict is
        # the one in `agent_runs`. Redacted at this door, not at each caller —
        # an operator pastes a credential into a task and `agent_runs` outlives
        # the session, is exported into support bundles, and is read by the
        # Helm. Same rule and same redactor as `chat_store.save_exchange`.
        self.run.task_text = task_text_for_column(user_message)
        self.run.tools_provided = tools_provided
        self.run.delivery_mode = delivery_mode
        self._start_time = time.monotonic()

        rendered_history: list[dict[str, Any]] = []
        for msg in conversation_history or []:
            rendered_history.append(_render_history_for_llm(msg))

        self.messages = [
            {"role": "system", "content": system_prompt},
            *rendered_history,
            *([{"role": ENGINE_CONTEXT_ROLE, "content": engine_context}] if engine_context else []),
            {
                "role": "user",
                "content": [{"type": "text", "text": user_message}, *user_images]
                if user_images
                else user_message,
            },
        ]
        from robothor.engine.task_context import install_context, make_context

        install_context(
            self.messages,
            make_context(
                user_message,
                conversation_history or [],
                run_id=self.run.id,
                mode="plan"
                if str(self.run.trigger_detail or "").startswith("plan:")
                else "execute",
            ),
        )
        if self.identity is not None:
            from dataclasses import asdict

            from robothor.engine.task_context import read_context

            record = read_context(self.messages)
            if record is not None:
                record["identity"] = asdict(self.identity)
                record["agent_id"] = self.run.agent_id
                install_context(self.messages, record)

        # Count this user turn for the memory-review nudge (Rip 1). Previously
        # never incremented, so the memory half of the background-review fork
        # could never reach its threshold. Accumulates across turns on a
        # persistent session.
        self._turns_since_memory += 1

    def record_llm_call(
        self,
        model: str,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cache_creation_tokens: int = 0,
        cache_read_tokens: int | None = None,
        duration_ms: int = 0,
        assistant_message: dict[str, Any] | None = None,
        *,
        input_tokens_estimated: bool = False,
        auxiliary: bool = False,
    ) -> RunStep:
        """Record usage. Auxiliary calls do not answer or add messages."""
        self._step_counter += 1
        step = RunStep(
            run_id=self.run_id,
            step_number=self._step_counter,
            step_type=StepType.LLM_CALL,
            model=model,
            input_tokens=input_tokens,
            input_tokens_estimated=input_tokens_estimated,
            output_tokens=output_tokens,
            cache_creation_tokens=cache_creation_tokens or None,
            cache_read_tokens=cache_read_tokens,
            started_at=datetime.now(UTC),
            completed_at=datetime.now(UTC),
            duration_ms=duration_ms,
        )
        self.run.steps.append(step)
        self.run.input_tokens += input_tokens or 0
        self.run.output_tokens += output_tokens or 0
        self.run.cache_creation_tokens += cache_creation_tokens
        self.run.cache_read_tokens += cache_read_tokens or 0

        if auxiliary:
            return step
        if model and model not in self.run.models_attempted:
            self.run.models_attempted.append(model)
        if model:
            self.run.model_used = model

        # Append assistant message to conversation.
        #
        # Redacted first. This is where a credential actually enters the
        # transcript: when the model calls `vault_set`, the provider's reply
        # carries the value inside `tool_calls[].function.arguments`, and this
        # list is re-sent to the provider on EVERY subsequent turn of the
        # session, copied into this step's `tool_output` under
        # ROBOTHOR_RECORD_ASSISTANT_TURNS, and serialised into the ShareGPT
        # trajectory when sampling is on. Redacting `tool_input` in
        # `record_tool_call` closed none of those — the value never travels
        # that way.
        if assistant_message:
            from robothor.secrets.redaction import redact_assistant_turn

            assistant_message = redact_assistant_turn(assistant_message)
            self.messages.append(assistant_message)
            # The turn is the one part of the reasoning chain that is not
            # reconstructible from the other steps, so it is the only part
            # worth persisting.
            if _recording_assistant_turns():
                step.tool_output = _capped_turn(assistant_message)

        return step

    def record_llm_attempt(
        self,
        model: str,
        *,
        duration_ms: int = 0,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cache_read_tokens: int | None = None,
        input_tokens_estimated: bool = False,
        error_message: str | None = None,
    ) -> RunStep:
        """Record one FAILED LLM attempt (DIAG 2026-09-13 §2.2).

        Until this existed, ``_do_llm_call`` wrote a single row built from the
        final successful response, so a retried empty or timeout left no row at
        all and the surviving row's ``duration_ms`` covered every attempt plus
        every backoff. An attempt row is diagnostics: it carries the tokens the
        attempt actually burned but is deliberately kept OUT of the run-level
        aggregates, which are fed from the billed response the cost is computed
        from. ``model_used`` is untouched — a failed attempt did not answer.
        """
        self._step_counter += 1
        step = RunStep(
            run_id=self.run_id,
            step_number=self._step_counter,
            step_type=StepType.LLM_CALL,
            model=model,
            input_tokens=input_tokens,
            input_tokens_estimated=input_tokens_estimated,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            started_at=datetime.now(UTC),
            completed_at=datetime.now(UTC),
            duration_ms=duration_ms,
            error_message=error_message,
        )
        self.run.steps.append(step)
        # Deliberately NOT appended to ``models_attempted``: that column means
        # "the models that actually served an LLM call" (detectors.py:879-881),
        # and ``check_primary_model_unreached`` decides "reached" by membership
        # alone. A primary that is dialled and always fails must never satisfy
        # it, or the detector that catches a dead primary can never fire again.
        # The failure is already fully described by this row.
        return step

    def record_tool_call(
        self,
        tool_name: str,
        tool_input: dict[str, Any],
        tool_output: dict[str, Any],
        tool_call_id: str,
        duration_ms: int = 0,
        error_message: str | None = None,
        *,
        batch_id: str = "",
        batch_position: int = 0,
        append_message: bool = True,
    ) -> RunStep:
        """Record a tool call + result step.

        The arguments are redacted on the way in. ``tool_input`` is persisted to
        ``agent_run_steps``, a row that outlives the run and is read by the
        verification pass, the guardrail engine, the run viewer and any support
        bundle — and ``vault_set`` carries a credential in its arguments by
        design, because storing one is its whole job. Per-argument, so that the
        key a write touched stays readable and the verification pass can still
        tell what a run did.

        Every name-keyed treatment below (redaction, the untrusted-content tag,
        skill text, offload read-back) judges the call that ran: for
        ``tool_call``, the wrapped tool and its arguments (wrapped_call.py).
        The step itself stays the wrapper's.
        """
        from robothor.secrets.redaction import redact_tool_arguments, redact_tool_result

        tool_input = redact_tool_arguments(tool_name, tool_input)
        call_name, call_args = inner_call(tool_name, tool_input)
        if call_name != tool_name and explicit_arguments(tool_input.get("arguments")) is not None:
            call_args = redact_tool_arguments(call_name, call_args)
            tool_input = {**tool_input, "arguments": call_args}
        # The result too, before anything stores or shows it: an `exec` that
        # prints a credentials file returns normally. A secret-returning tool
        # (SECRET_RESULT_TOOLS, a `tool_call` wrapper judged by the tool it
        # reaches) still hands the model its result unchanged.
        model_output = tool_output
        tool_output = redact_tool_result(tool_output)
        if _effective_tool(tool_name, tool_input) not in SECRET_RESULT_TOOLS:
            model_output = tool_output

        self._step_counter += 1
        step = RunStep(
            run_id=self.run_id,
            step_number=self._step_counter,
            step_type=StepType.TOOL_CALL,
            tool_name=tool_name,
            tool_input=tool_input,
            tool_output=tool_output,
            started_at=datetime.now(UTC),
            completed_at=datetime.now(UTC),
            duration_ms=duration_ms,
            error_message=error_message,
            batch_id=batch_id or None,
            batch_position=batch_position,
        )
        self.run.steps.append(step)

        # The observation ledgers, before the `append_message` return below and
        # not after it. A snippet's proxied calls never put a message in front
        # of the model, and they are precisely the calls the measured run threw
        # its evidence away in — a hook that ran only for turn-level calls would
        # have been blind to all nineteen of them.
        from robothor.engine.observation_ledger import observe_tool_call
        from robothor.engine.skill_contract import remember_skill_text

        observe_tool_call(self, step)
        # A skill body is where some tasks state the output path they will be
        # graded on, and `task_text_for_run` reads only the prompt. Kept here
        # so the contract, the check-in and the finalizer all read the same
        # source — three consumers that must never disagree.
        remember_skill_text(self, call_name, tool_output)

        # An `exec` spill is an offloaded artifact by every property that
        # matters: the model was handed a path instead of the content and is
        # being told to read it back. Putting it on the same ledger is what
        # stops that read_file from being re-offloaded into a second stub, the
        # loop that kept the offload mechanism disabled for a year.
        if isinstance(tool_output, dict):
            for key in ("stdout_path", "stderr_path"):
                spilled = tool_output.get(key)
                if isinstance(spilled, str) and spilled:
                    self._offloaded_paths.add(spilled)

        # A proxied call — one a snippet made through `genus_tools` inside
        # `execute_code` — is a STEP but not a TURN: it earns its row in the
        # ledger and its audit entry, and it must not put a `tool` message in
        # front of the model, because the whole point of the code path is that
        # fifty lookups cost one turn's context rather than fifty.
        if not append_message:
            return step

        # Append tool result to conversation.
        #
        # A tool result carrying image data becomes a real image content block
        # so the agent's own model can SEE it. Keyed on the output SHAPE, not
        # on a list of blessed tool names: this was `{"desktop_screenshot",
        # "browser"}` until 2026-08-25, which meant no tool could ever show an
        # agent a file. Four benchmark tasks that hand the agent a PNG scored
        # zero against a competing harness feeding the same multimodal model
        # the same picture.
        #
        # Convention: `image_base64` (+ optional `image_mime`), or the older
        # `screenshot_base64`, which is PNG by definition.
        if isinstance(model_output, dict):
            b64_data = model_output.get("image_base64") or model_output.get("screenshot_base64")
            if b64_data and isinstance(b64_data, str):
                mime = tool_output.get("image_mime") or "image/png"
                w = tool_output.get("width", "?")
                h = tool_output.get("height", "?")
                # The caption is what SURVIVES a strip: `strip_image_blocks`
                # keeps the text blocks and drops the picture, so naming the
                # file here is the difference between an agent that knows which
                # image it failed to see and one that is left holding "Image
                # (40x30)".
                caption = f"Image ({w}x{h})"
                if tool_output.get("path"):
                    caption += f" from {tool_output['path']}"
                if tool_output.get("note"):
                    caption += f" — {tool_output['note']}"
                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call_id,
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:{mime};base64,{b64_data}"},
                            },
                            {"type": "text", "text": caption},
                        ],
                    }
                )
                return step

        content = json.dumps(model_output, default=str)
        raw_len = len(content)

        # Offload large results to temp file, keeping summary + path in context
        self._last_offload_path = None
        is_readback = self._is_offload_readback(call_name, call_args)
        if self._offloads_over and len(content) > self._offloads_over and not is_readback:
            content = self._offload_tool_result(content, tool_name)
        elif call_name == "search_memory":
            content = compact_memory_results(model_output, content)

        # Symbolic short-term memory (Rip 13): build a per-run task-state graph
        # node for this step. Observe-safe — does NOT change `content`; the
        # runner injects the graph only in enforce mode.
        self._record_symbol_node(tool_name, tool_output, raw_len)

        # Wrap untrusted external data with tags so the LLM sees a boundary
        if call_name in EXTERNAL_DATA_TOOLS:
            # Neutralised for the closing tag, as hook output is.
            content = (
                f'<untrusted_content source="{call_name}">\n'
                f"{neutralise_boundary(content)}\n</untrusted_content>"
            )

        self.messages.append(
            {
                "role": "tool",
                "tool_call_id": tool_call_id,
                "content": content,
                "offload_readback": is_readback,
            }
        )

        return step

    def record_error(self, error_message: str, traceback: str | None = None) -> RunStep:
        """Record an error step."""
        self._step_counter += 1
        step = RunStep(
            run_id=self.run_id,
            step_number=self._step_counter,
            step_type=StepType.ERROR,
            error_message=error_message,
            started_at=datetime.now(UTC),
            completed_at=datetime.now(UTC),
        )
        self.run.steps.append(step)
        return step

    def _finalize_symbol_graph(self) -> None:
        """Log symbolic-memory token savings (observe value) and clear the graph."""
        from robothor.engine.feature_flags import symbolic_memory_mode

        if symbolic_memory_mode() == "off":
            return
        try:
            from robothor.engine.symbolic_memory import clear_graph, get_graph

            graph = get_graph(self.run_id)
            if graph and graph.nodes:
                s = graph.savings()
                logger.info(
                    "symbolic_memory run=%s nodes=%d raw_tokens=%d graph_tokens=%d saved=%d",
                    self.run_id,
                    s["nodes"],
                    s["raw_tokens"],
                    s["graph_tokens"],
                    s["saved_tokens"],
                )
            clear_graph(self.run_id)
        except Exception:  # noqa: BLE001
            logger.debug("symbol graph finalize skipped")

    def mark_interrupted(self, note: str | None = None) -> None:
        """Record that the operator halted this run at a checkpoint."""
        self._interrupted = True
        self._interrupt_note = note or "Operator halted the run."

    @property
    def was_interrupted(self) -> bool:
        return self._interrupted

    def complete(self, output_text: str | None = None) -> AgentRun:
        """Mark the run as completed successfully."""
        self.run.status = RunStatus.COMPLETED
        self.run.completed_at = datetime.now(UTC)
        self.run.output_text = output_text
        if self._start_time:
            self.run.duration_ms = int((time.monotonic() - self._start_time) * 1000)
        self._finalize_symbol_graph()
        return self.run

    def cancelled(self, reason: str | None = None, traceback: str | None = None) -> AgentRun:
        """Mark the run as cancelled (e.g. operator interrupt, engine restart).

        ``traceback`` carries the cancel diagnostic (who else was alive, the
        watchdog's last touch) that `timeout()` already accepted. Without it,
        moving external cancellation off `timeout` would have silently dropped
        the noon-storm evidence.
        """
        self.run.status = RunStatus.CANCELLED
        self.run.completed_at = datetime.now(UTC)
        self.run.error_message = reason or "Run cancelled"
        if traceback:
            self.run.error_traceback = traceback
        self.run.output_text = self.get_final_text() or None
        if self._start_time:
            self.run.duration_ms = int((time.monotonic() - self._start_time) * 1000)
        return self.run

    def fail(self, error_message: str, traceback: str | None = None) -> AgentRun:
        """Mark the run as failed."""
        self.run.status = RunStatus.FAILED
        self.run.completed_at = datetime.now(UTC)
        self.run.error_message = error_message
        self.run.error_traceback = traceback
        if self._start_time:
            self.run.duration_ms = int((time.monotonic() - self._start_time) * 1000)
        self._finalize_symbol_graph()
        return self.run

    def timeout(self, reason: str | None = None, traceback: str | None = None) -> AgentRun:
        """Mark the run as timed out.

        Pass ``reason`` to record a specific cause (e.g. the stall
        watchdog's abort reason with last-activity context). When
        omitted, falls back to a generic message.

        Pass ``traceback`` to record diagnostic context (e.g. the
        cancel-source dump from runner's external-cancel branch). It
        lands in agent_runs.error_traceback for post-mortem queries.
        """
        self.run.status = RunStatus.TIMEOUT
        self.run.completed_at = datetime.now(UTC)
        self.run.error_message = reason or "Agent execution timed out"
        if traceback is not None:
            self.run.error_traceback = traceback
        if self._start_time:
            self.run.duration_ms = int((time.monotonic() - self._start_time) * 1000)
        self._finalize_symbol_graph()
        return self.run

    def check_budget(self, token_budget: int = 0, max_cost_usd: float = 0.0) -> str:
        """Check token budget and cost budget status.

        Returns: "exhausted", "warning", or "ok"

        When ``hard_budget`` is enabled on the agent config, callers should
        treat "exhausted" as a hard stop signal.
        """
        # Cost-based check (takes precedence)
        if max_cost_usd > 0 and self.run.total_cost_usd >= max_cost_usd:
            return "exhausted"
        if max_cost_usd > 0 and self.run.total_cost_usd >= max_cost_usd * 0.8:
            return "warning"
        # Token-based check
        if token_budget > 0:
            total_tokens = self.run.input_tokens + self.run.output_tokens
            if total_tokens >= token_budget:
                return "exhausted"
            if total_tokens >= token_budget * 0.8:
                return "warning"
        return "ok"

    def project_next_call_cost(self) -> float:
        """Estimate the cost of the next LLM call from rolling average of recent calls."""
        if not self._step_costs:
            return 0.0
        recent = self._step_costs[-3:]  # last 3 calls
        return sum(recent) / len(recent)

    def record_step_cost(self, cost: float) -> None:
        """Record an LLM call cost for projection purposes."""
        self._step_costs.append(cost)

    # ── Incremental step persistence ────────────────────────────────

    def flush_new_steps_sync(self) -> int:
        """Persist any steps that haven't reached the DB yet.

        Called synchronously (expected to be invoked via
        ``run_in_executor`` from the async run loop) after each
        iteration and at key progress boundaries, so a cancelled or
        timed-out run still leaves a per-step audit trail. Safe to
        call repeatedly — only unpublished steps are written.

        Uses ``self.run.persisted_step_count`` as the boundary so
        ``_persist_run_sync`` can see the index and avoid re-inserting
        already-committed rows.

        Returns the number of steps that were flushed.
        """
        # The run row was never created (deterministic INSERT rejection, e.g.
        # a CHECK-constraint violation) — every step insert would fail the
        # run_id FK, so don't attempt any.
        if self.run.tracking_disabled:
            return 0

        # Lazy import to avoid circular dep at module load.
        from robothor.engine.tracking import create_step, create_steps_batch

        start = self.run.persisted_step_count
        pending = self.run.steps[start:]
        if not pending:
            return 0
        try:
            create_steps_batch(pending)
        except Exception:
            # Fall back to per-step inserts so a single malformed
            # step doesn't sink the whole batch.
            for step in pending:
                try:
                    create_step(step)
                except Exception as e:
                    # The class only: a DB error can quote the row, tool output included.
                    logger.warning("Failed to record step: %s", type(e).__name__)
        self.run.persisted_step_count = len(self.run.steps)
        return len(pending)

    # ── Eager tool result compression ──────────────────────────────

    def _is_offload_readback(self, tool_name: str, tool_input: dict[str, Any]) -> bool:
        """True when this call reads BACK an offloaded artifact.

        Exact first: the session's own ledger. Prefix+tempdir shape second, so
        an artifact from another run (or a session restored from DB, whose
        in-memory ledger is empty) cannot loop either. The shape check demands
        both the offload filename convention AND the temp directory — an
        ordinary huge file named tool_*.txt in a project dir still offloads.
        """
        if tool_name != "read_file":
            return False
        path = str(tool_input.get("path", "") or "")
        if not path:
            return False
        if path in self._offloaded_paths:
            return True
        p = Path(path)
        in_tmp = str(p.resolve().parent) == tempfile.gettempdir()
        return in_tmp and p.name.startswith("tool_") and p.name.endswith(".txt")

    @property
    def _offloads_over(self) -> int:
        """Longer results than this go to a file; 0, none do. A private chat's never
        do: the file is in clear and outlives the chat."""
        return 0 if is_private_run(self.run) else self._tool_offload_threshold

    def _offload_tool_result(self, content: str, tool_name: str) -> str:
        """Write large tool result to temp file, return summary + file path."""
        from robothor.engine.compaction import extract_tool_summary

        summary = extract_tool_summary(content)
        fd, path = tempfile.mkstemp(prefix=f"tool_{tool_name}_", suffix=".txt")
        with os.fdopen(fd, "w") as f:
            f.write(content)
        self._last_offload_path = path  # picked up for the symbol graph node
        self._offloaded_paths.add(path)
        return f"{summary}\n[Full output: {path} — use read_file to retrieve if needed]"

    def _record_symbol_node(self, tool_name: str, tool_output: Any, raw_len: int) -> None:
        """Add a symbol-graph node for this tool step (Rip 13). Best-effort."""
        from robothor.engine.feature_flags import symbolic_memory_mode

        if symbolic_memory_mode() == "off":
            return
        try:
            from robothor.engine.compaction import extract_tool_summary
            from robothor.engine.symbolic_memory import get_or_create_graph

            raw = json.dumps(tool_output, default=str)
            summary = extract_tool_summary(raw) if raw_len > 200 else raw
            graph = get_or_create_graph(self.run_id)
            graph.add_node(
                tool_name,
                summary,
                ref_path=self._last_offload_path,
                full_chars=raw_len,
            )
        except Exception:  # noqa: BLE001 — never break tool recording
            # A constant: the error's text can quote the tool output it choked on.
            logger.debug("symbol node skipped for one tool call")

    def thin_previous_tool_results(self, protect_after_index: int) -> int:
        """Compress tool results from previous iterations to one-line summaries.

        Args:
            protect_after_index: Messages at or after this index keep full content.

        Returns:
            Characters saved.
        """
        from robothor.engine.compaction import TOOL_SUMMARY_MIN_CHARS, extract_tool_summary

        chars_saved = 0
        for i, msg in enumerate(self.messages):
            if i >= protect_after_index:
                break
            if msg.get("role") != "tool":
                continue
            content = msg.get("content", "")
            if not isinstance(content, str) or len(content) < TOOL_SUMMARY_MIN_CHARS:
                continue
            if "[Full output:" in content:
                # Already an offload stub — the summary plus the retrieval
                # pointer. Thinning it again would destroy the pointer.
                continue
            if msg.get("offload_readback"):
                # A read-back of an offloaded artifact is the agent's only copy
                # of that data. Re-thinning it re-offloads it and hands back a
                # stub, so the agent reads again — the loop this exemption
                # exists to break. The ledger marked it loop-exempt at record
                # time; honor that here.
                continue
            summary = extract_tool_summary(content)
            if len(summary) >= len(content):
                continue
            # Thinning must never destroy the ONLY copy. Offload only covers
            # results above its threshold, so a mid-size result thinned to a
            # one-line summary used to vanish with no recovery path — the gap
            # that made "lossless in combination" false. When this session has
            # offloading configured, spill the full content to disk first and
            # carry the standard retrieval stub; the read-back is loop-exempt
            # via the offload ledger. With offloading disabled, the historical
            # lossy contract stands rather than writing temp files nobody
            # opted into.
            if self._offloads_over:
                summary = self._offload_tool_result(content, "thinned")
            chars_saved += len(content) - len(summary)
            msg["content"] = summary
        return chars_saved

    def get_final_text(self) -> str | None:
        """Extract the final assistant text from the conversation.

        Handles both plain string content and list-of-blocks content
        (e.g. thinking + text blocks from extended thinking responses).
        """
        for msg in reversed(self.messages):
            # An answer already sent as an interim (live_inbox.py) is not the
            # result: the run was extended past it to answer a follow-up.
            if msg.get("role") != "assistant" or msg.get("_superseded"):
                continue
            content = msg.get("content")
            if not content:
                continue
            if isinstance(content, list):
                text_parts = [
                    b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text"
                ]
                return "\n".join(text_parts) if text_parts else None
            return str(content)
        return None

    def to_markdown(self) -> str:
        """Export this session as structured markdown."""
        from robothor.engine.export import agent_session_to_markdown

        return agent_session_to_markdown(self)
