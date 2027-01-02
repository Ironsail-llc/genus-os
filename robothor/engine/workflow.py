"""
Declarative Workflow Engine — multi-step agent pipelines with conditional routing.

Workflows are defined in YAML files (docs/workflows/*.yaml) alongside agent
manifests. The engine loads them at startup and executes them when triggered
by hooks, cron, or manual invocation. An admin's edit of one takes its place
while the engine runs (``workflow_texts``).

Step types:
  - agent:     Run an existing agent via runner.execute()
  - tool:      Call a tool directly (skip LLM)
  - condition: Branch based on previous step output
  - transform: Reshape data between steps
  - noop:      Explicit pipeline end marker

Usage:
    engine = WorkflowEngine(config, runner)
    engine.load_workflows(Path("docs/workflows"))
    run = await engine.execute("email-pipeline", "hook", "email:email.new")
"""

from __future__ import annotations

import ast as _ast
import asyncio
import contextlib
import json
import logging
import math
import operator as _op
import re
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import yaml

from robothor.engine.models import (
    ConditionBranch,
    RunStatus,
    TriggerType,
    WorkflowDef,
    WorkflowRun,
    WorkflowStepDef,
    WorkflowStepResult,
    WorkflowStepStatus,
    WorkflowStepType,
    WorkflowTriggerDef,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from robothor.engine.approvals import ApprovalRequest
    from robothor.engine.config import EngineConfig
    from robothor.engine.runner import AgentRunner

from robothor.engine import workflow_budget  # noqa: E402
from robothor.engine.lanes import Lane, run_slot  # noqa: E402
from robothor.engine.sanitize import sanitize_log as _sanitize  # noqa: E402

logger = logging.getLogger(__name__)

#: Run-context key listing the steps currently in flight. A step cancelled by
#: the workflow deadline leaves its id behind on purpose — it is what lets the
#: timeout finalizer say WHICH step ate the budget instead of "Timed out after
#: 900s".
#:
#: A LIST, not a single id: parallel branches run concurrently under
#: ``asyncio.gather`` and share one ``run.context``, so a single key meant the
#: last branch to start overwrote the others and the first to finish erased the
#: key for all of them.
IN_FLIGHT_STEP_KEY = "_in_flight_steps"

#: Run-context key recording which step ids have already been dispatched, so a
#: first dispatch does not pay for a close-out UPDATE that can only ever match
#: zero rows. Survives suspend/resume with the rest of the context.
DISPATCHED_STEPS_KEY = "_dispatched_steps"

#: Run-context key with the text of the workflow a run started with, while the run
#: waits for an approval: it finishes on that one, whatever is in force by then.
STARTED_WITH_KEY = "_definition"

#: Ceiling on the JSON stored for one step's ``tool_input`` or ``tool_output``.
#: A larger payload is replaced by a truncation marker carrying a preview, so
#: one oversized tool call can neither bloat the table nor fail the run.
STEP_IO_MAX_BYTES = 64 * 1024


def _jsonb_safe(value: Any) -> Any:
    """``value`` with NUL characters dropped and non-finite floats as text."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {
            (k.replace("\x00", "") if isinstance(k, str) else k): _jsonb_safe(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_jsonb_safe(v) for v in value]
    return value


def _jsonb_default(value: Any) -> str:
    return str(value).replace("\x00", "")


def _capped_json(value: Any, limit: int = STEP_IO_MAX_BYTES) -> str | None:
    """Serialise a step input or output for JSONB, capped at ``limit`` bytes.

    Over the cap, the value becomes ``{"_truncated": true, "original_bytes":
    N, "preview": "<the start of its JSON>"}``, still valid JSON and still
    within the cap.
    """
    if value is None:
        return None
    # allow_nan=False and no NUL: Postgres JSONB rejects both, and a rejected
    # value would lose the whole step row, not just this column.
    text = json.dumps(_jsonb_safe(value), default=_jsonb_default, allow_nan=False)
    size = len(text.encode())
    if size <= limit:
        return text
    preview = text.encode()[:limit].decode("utf-8", "ignore")
    while True:
        marker = json.dumps(
            {"_truncated": True, "original_bytes": size, "preview": preview},
            ensure_ascii=False,
        )
        excess = len(marker.encode()) - limit
        if excess <= 0 or not preview:
            return marker
        preview = preview[: max(0, len(preview) - excess)]


def _stored_tool_input(result: WorkflowStepResult, *, context: Any = None) -> str | None:
    """A step's tool input as it is persisted: redacted, then capped.

    The same rule as ``agent_run_steps.tool_input``
    (``session.record_tool_call``): the row outlives the run and is served by
    the run-detail routes, so a credential-named argument or a ``vault_set``
    value is stored as the placeholder. The tool itself still receives the
    real arguments from ``result.tool_input``.
    """
    from robothor.secrets.redaction import redact_tool_arguments

    if result.tool_input is None:
        return None
    args = _safe_workflow_data(result.tool_input, related=context)
    return _capped_json(redact_tool_arguments(result.tool_name or "", args))


# Safe expression evaluator for workflow templates/conditions. Replaces raw
# eval(): even with __builtins__={} the old approach allowed attribute chains
# like value.__class__.__bases__[0].__subclasses__() to escape. This whitelists
# AST node types, blocks dunder attribute access, and permits only a fixed set
# of helper functions.
_SAFE_BINOPS: dict[type, Any] = {
    _ast.Add: _op.add,
    _ast.Sub: _op.sub,
    _ast.Mult: _op.mul,
    _ast.Div: _op.truediv,
    _ast.FloorDiv: _op.floordiv,
    _ast.Mod: _op.mod,
    _ast.Pow: _op.pow,
}
_SAFE_CMP: dict[type, Any] = {
    _ast.Eq: _op.eq,
    _ast.NotEq: _op.ne,
    _ast.Lt: _op.lt,
    _ast.LtE: _op.le,
    _ast.Gt: _op.gt,
    _ast.GtE: _op.ge,
    _ast.In: lambda a, b: a in b,
    _ast.NotIn: lambda a, b: a not in b,
    _ast.Is: _op.is_,
    _ast.IsNot: _op.is_not,
}
_SAFE_FUNCS: dict[str, Any] = {
    "len": len,
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "abs": abs,
    "min": min,
    "max": max,
    "round": round,
    "sum": sum,
}


def _safe_eval(expr: str, context: dict[str, Any]) -> Any:
    """Evaluate a restricted Python expression against ``context`` (no eval())."""
    return _eval_node(_ast.parse(expr, mode="eval").body, context)


def _eval_node(node: Any, ctx: dict[str, Any]) -> Any:  # noqa: PLR0911
    if isinstance(node, _ast.Constant):
        return node.value
    if isinstance(node, _ast.Name):
        if node.id in ctx:
            return ctx[node.id]
        if node.id in _SAFE_FUNCS:
            return _SAFE_FUNCS[node.id]
        raise ValueError(f"unknown name: {node.id}")
    if isinstance(node, _ast.Attribute):
        if node.attr.startswith("_"):
            raise ValueError("private attribute access blocked")
        obj = _eval_node(node.value, ctx)
        if obj is None:
            return None  # an optional field that is absent: render it empty
        return obj.get(node.attr) if isinstance(obj, dict) else getattr(obj, node.attr)
    if isinstance(node, _ast.Subscript):
        return _eval_node(node.value, ctx)[_eval_node(node.slice, ctx)]
    if isinstance(node, _ast.BinOp) and type(node.op) in _SAFE_BINOPS:
        return _SAFE_BINOPS[type(node.op)](_eval_node(node.left, ctx), _eval_node(node.right, ctx))
    if isinstance(node, _ast.UnaryOp):
        val = _eval_node(node.operand, ctx)
        if isinstance(node.op, _ast.Not):
            return not val
        if isinstance(node.op, _ast.USub):
            return -val
        if isinstance(node.op, _ast.UAdd):
            return +val
        raise ValueError("unary op not allowed")
    if isinstance(node, _ast.BoolOp):
        result: Any = isinstance(node.op, _ast.And)
        for v in node.values:
            result = _eval_node(v, ctx)
            if isinstance(node.op, _ast.And) and not result:
                return result
            if isinstance(node.op, _ast.Or) and result:
                return result
        return result
    if isinstance(node, _ast.Compare):
        left = _eval_node(node.left, ctx)
        for op, comp in zip(node.ops, node.comparators, strict=False):
            right = _eval_node(comp, ctx)
            fn = _SAFE_CMP.get(type(op))
            if fn is None:
                raise ValueError("comparison not allowed")
            if not fn(left, right):
                return False
            left = right
        return True
    if isinstance(node, _ast.Call):
        fn = _eval_node(node.func, ctx)
        if fn not in _SAFE_FUNCS.values():
            raise ValueError("only whitelisted functions may be called")
        return fn(*[_eval_node(a, ctx) for a in node.args])
    if isinstance(node, _ast.List):
        return [_eval_node(e, ctx) for e in node.elts]
    if isinstance(node, _ast.Tuple):
        return tuple(_eval_node(e, ctx) for e in node.elts)
    raise ValueError(f"unsupported expression: {type(node).__name__}")


# Template pattern: {{ expr }}
_TEMPLATE_RE = re.compile(r"\{\{\s*(.+?)\s*\}\}")

# Backoff schedule (seconds) between retries of a failed step when the step
# declares retry_count > 0. First retry waits 60s, every later retry 300s.
# All retries run inside the workflow's asyncio.timeout, so the workflow
# deadline still bounds the total budget.
_RETRY_BACKOFF_SECONDS: tuple[int, ...] = (60, 300)


# A step the tool-call rate limit blocks polls it again after 5 s, doubling
# to 30 s, until it is admitted or the workflow deadline ends the wait.
_RATE_LIMIT_WAIT_SECONDS = 5
_MAX_RATE_LIMIT_WAIT_SECONDS = 30


def _run_lock_key(wf: WorkflowDef, key: str | None = None) -> str | None:
    """The one lock key a workflow's runs take and release; None when they overlap.

    A workflow with a ``concurrency_key`` takes one lock per rendered ``key``.
    """
    if wf.concurrent:
        return None
    if wf.concurrency_key:
        return f"workflow:{wf.id}:key:{key}"
    return f"workflow:{wf.id}"


def _overlaps(wf: WorkflowDef) -> bool:
    """Whether runs of the workflow may run at once: concurrent, or keyed."""
    return wf.concurrent or bool(wf.concurrency_key)


class _AgentBusyError(Exception):
    """A busy-agent wait reached the deadline margin (``_acquire_agent_instance``)."""


class _UncertainApprovalCheckpointError(Exception):
    """The database did not confirm whether a waiting checkpoint committed."""

    def __init__(self, result: WorkflowStepResult, step: WorkflowStepDef, request: ApprovalRequest):
        self.step = step
        self.request = request
        super().__init__("approval checkpoint outcome could not be verified")
        self.step_id = result.step_id
        self.started_at = result.started_at


def _retry_delay(attempt: int) -> int:
    """Backoff before retry ``attempt`` (0-based): 60s, then 300s thereafter."""
    if not _RETRY_BACKOFF_SECONDS:
        return 0
    return _RETRY_BACKOFF_SECONDS[min(attempt, len(_RETRY_BACKOFF_SECONDS) - 1)]


def _render_template(template: str, context: dict[str, Any]) -> str:
    """Render {{ expr }} templates against context dict.

    The template comes from the workflow's text, which only a shipped file, an
    instance's operator, or an owner or admin (``workflow_texts``) writes; the
    context is data and is never evaluated.
    """

    def _replace(match: re.Match[str]) -> str:
        expr = match.group(1)
        try:
            result = _safe_eval(expr, context)
            if result is None:
                logger.debug("Template %r has no value: rendered empty", expr)
                return ""
            return str(result)
        except Exception as e:
            logger.warning("Template eval failed for '%s': %s", expr, e)
            return str(match.group(0))

    return str(_TEMPLATE_RE.sub(_replace, template))


def _eval_condition(expression: str, value: Any) -> bool:
    """Evaluate a condition expression with 'value' as the input variable."""
    try:
        return bool(_safe_eval(expression, {"value": value}))
    except Exception as e:
        logger.warning("Condition eval failed for '%s': %s", expression, e)
        return False


def _trigger_match(trigger: dict[str, Any]) -> dict[str, Any] | None:
    """A hook trigger's ``match`` mapping, ``{}`` when absent, None when it is not a mapping."""
    raw = trigger.get("match")
    if raw is None:
        return {}
    return {str(k): v for k, v in raw.items()} if isinstance(raw, dict) else None


#: How soon an agent step whose agent is busy first looks again; each later
#: look waits twice as long, up to :data:`AGENT_INSTANCE_MAX_WAIT_SECONDS`.
AGENT_INSTANCE_WAIT_SECONDS = 0.5
AGENT_INSTANCE_MAX_WAIT_SECONDS = 5.0

#: Of the workflow's deadline, what a busy-agent wait leaves unspent, so the
#: step fails as busy (and ``on_failure`` applies) before the run times out.
AGENT_BUSY_DEADLINE_MARGIN_SECONDS = 1.0


def _concurrency_key(data: dict[str, Any]) -> str:
    """The workflow's ``concurrency_key`` template; empty when unset."""
    if "concurrency_key" not in data:
        return ""
    key = data["concurrency_key"]
    if not isinstance(key, str) or not key.strip():
        raise ValueError(
            f"workflow {data.get('id')!r}: concurrency_key must be a non-empty string "
            "(a template such as '{{ event.payload.case_id }}')"
        )
    return key


def render_concurrency_key(template: str, context: dict[str, Any]) -> str | None:
    """Render a ``concurrency_key`` strictly; None when it has no value (or is unset).

    Unlike :func:`_render_template`, an expression that fails or has no value
    is not left in place or rendered empty: a run whose key cannot be known
    must not share a key with every other such run.
    """
    if not template:
        return None
    failed = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal failed
        try:
            value = _safe_eval(match.group(1), context)
        except Exception:
            value = None
        if value is None or not str(value).strip():
            failed = True
            return ""
        return str(value)

    rendered = _TEMPLATE_RE.sub(_replace, template).strip()
    return None if failed or not rendered else rendered


def parse_workflow(data: dict[str, Any]) -> WorkflowDef:
    """Parse a workflow definition from a YAML dict."""
    concurrency_key = _concurrency_key(data)
    for t in data.get("triggers", []):
        if _trigger_match(t) is None:
            # Dropped, not widened to every event of its type (as config.py does).
            logger.warning(
                "Workflow %r: a trigger's match is not a mapping; trigger skipped",
                data.get("id"),
            )
    triggers = [
        WorkflowTriggerDef(
            type=t.get("type", ""),
            stream=t.get("stream", ""),
            event_type=t.get("event_type", ""),
            cron=t.get("cron", ""),
            timezone=t.get("timezone", "America/New_York"),
            requeue_if_busy=bool(t.get("requeue_if_busy", False)),
            concurrent=bool(t.get("concurrent", False)),
            match=_trigger_match(t) or {},
        )
        for t in data.get("triggers", [])
        if _trigger_match(t) is not None
    ]
    # A concurrent workflow is never busy, so a busy requeue could never fire.
    if any(t.concurrent for t in triggers) and any(t.requeue_if_busy for t in triggers):
        raise ValueError(
            f"workflow {data.get('id')!r}: a concurrent trigger cannot be combined with "
            "requeue_if_busy (concurrent runs are never busy)"
        )
    # A key already lets different keys overlap; concurrent would drop the
    # one-run-per-key promise.
    if concurrency_key and any(t.concurrent for t in triggers):
        raise ValueError(
            f"workflow {data.get('id')!r}: concurrency_key cannot be combined with a "
            "concurrent trigger (runs with different keys already overlap)"
        )

    def _parse_step(s: dict[str, Any], *, inside_parallel: bool = False) -> WorkflowStepDef:
        step_type = WorkflowStepType(s.get("type", "noop"))
        tool_timeout = s.get("tool_timeout_seconds", 120)
        if type(tool_timeout) is not int or not 1 <= tool_timeout <= 3600:
            raise ValueError(
                f"step {s.get('id')!r}: tool_timeout_seconds must be an integer from 1 to 3600"
            )

        if inside_parallel and step_type == WorkflowStepType.PARALLEL:
            raise ValueError(f"step {s.get('id')!r}: nested parallel steps are not supported")
        if inside_parallel and step_type == WorkflowStepType.CONDITION:
            # A condition's goto has no meaning inside a concurrent branch
            # set — flow control stays at the top level.
            raise ValueError(f"step {s.get('id')!r}: condition steps cannot run inside parallel")
        if inside_parallel and step_type == WorkflowStepType.APPROVAL:
            # Suspending one branch of a fan-out would strand the others: the
            # run has one resume point, not one per branch. Gate BEFORE the
            # parallel step instead.
            raise ValueError(f"step {s.get('id')!r}: approval steps cannot run inside parallel")

        if step_type in (WorkflowStepType.LLM, WorkflowStepType.CLASSIFY):
            if not s.get("prompt"):
                raise ValueError(f"step {s.get('id')!r}: {step_type.value} steps require a prompt")
            if step_type == WorkflowStepType.CLASSIFY:
                cats = s.get("categories")
                if not isinstance(cats, list) or not [c for c in cats if str(c).strip()]:
                    raise ValueError(
                        f"step {s.get('id')!r}: classify steps require non-empty categories"
                    )

        if step_type == WorkflowStepType.APPROVAL:
            if not s.get("prompt"):
                raise ValueError(f"step {s.get('id')!r}: approval steps require a prompt")
            on_timeout = s.get("on_timeout", "abort")
            if on_timeout not in ("abort", "approve", "reject"):
                raise ValueError(
                    f"step {s.get('id')!r}: on_timeout must be abort, approve, or reject "
                    f"(got {on_timeout!r})"
                )

        branches = [
            ConditionBranch(
                when=b.get("when"),
                otherwise=b.get("otherwise", False),
                goto=b.get("goto", ""),
            )
            for b in s.get("branches", [])
        ]
        parallel_steps = [
            _parse_step(sub, inside_parallel=True) for sub in s.get("parallel_steps", [])
        ]

        tool_args = s.get("tool_args") or {}
        if not isinstance(tool_args, dict):
            raise ValueError(
                f"step {s.get('id')!r}: tool_args must be a mapping "
                f"(got {type(tool_args).__name__})"
            )

        return WorkflowStepDef(
            id=s["id"],
            type=step_type,
            agent_id=s.get("agent_id", ""),
            message=s.get("message", ""),
            tool_name=s.get("tool_name", ""),
            tool_args=tool_args,
            tool_timeout_seconds=tool_timeout,
            input_expr=s.get("input", ""),
            branches=branches,
            transform_expr=s.get("expression", ""),
            parallel_steps=parallel_steps,
            max_concurrent=s.get("max_concurrent", 0),
            prompt=s.get("prompt", ""),
            system_prompt=s.get("system_prompt", ""),
            model=str(s.get("model", "") or ""),
            categories=[str(c) for c in (s.get("categories") or [])],
            output_schema=s.get("output_schema"),
            temperature=float(s.get("temperature", 0.0)),
            max_tokens=int(s.get("max_tokens", 512)),
            approval_timeout_hours=s.get("approval_timeout_hours", 24),
            on_timeout=s.get("on_timeout", "abort"),
            on_reject=s.get("on_reject", ""),
            on_failure=s.get("on_failure", "abort"),
            retry_count=s.get("retry_count", 0),
            next=s.get("next", ""),
        )

    steps = [_parse_step(s) for s in data.get("steps", [])]

    # Branch results land in run.context["steps"] beside top-level results, so
    # every step id — at either level — must be unique.
    seen_ids: set[str] = set()
    for step in steps:
        for sid in (step.id, *(b.id for b in step.parallel_steps)):
            if sid in seen_ids:
                raise ValueError(f"duplicate step id {sid!r} in workflow {data.get('id')!r}")
            seen_ids.add(sid)

    # An agent step waits for its agent's lock (_run_agent_step). In a
    # concurrent workflow a burst would start every run at once and leave all
    # but one waiting on that lock until they fail as busy. A workflow with a
    # concurrency_key may have them: each key's run holds its own lock.
    if any(t.concurrent for t in triggers):
        for step in steps:
            for candidate in (step, *step.parallel_steps):
                if candidate.type == WorkflowStepType.AGENT:
                    raise ValueError(
                        f"workflow {data.get('id')!r}: a concurrent workflow cannot have "
                        f"agent steps (step {candidate.id!r}); overlapping runs would wait on "
                        "the busy agent. Set a concurrency_key to run one per key instead"
                    )

    rate_limit = data.get("rate_limit_per_minute", 0)
    if "rate_limit_per_minute" in data and (
        not isinstance(rate_limit, int) or isinstance(rate_limit, bool) or rate_limit < 1
    ):
        raise ValueError(
            f"workflow {data.get('id')!r}: rate_limit_per_minute must be a positive integer"
        )

    delivery = data.get("delivery", {})

    return WorkflowDef(
        id=data["id"],
        name=data.get("name", data["id"]),
        description=data.get("description", ""),
        version=data.get("version", ""),
        triggers=triggers,
        steps=steps,
        timeout_seconds=data.get("timeout_seconds", 900),
        rate_limit_per_minute=rate_limit,
        delivery_mode=delivery.get("mode", "none"),
        delivery_channel=delivery.get("channel", ""),
        delivery_to=delivery.get("to", ""),
        concurrency_key=concurrency_key,
    )


#: Consecutive failed/timed-out cron runs of the same workflow required before
#: escalating to a critical Telegram page.
WORKFLOW_FAILURE_PAGE_THRESHOLD = 3

#: Minimum interval (seconds) between critical Telegram pages for the same
#: failing workflow.
WORKFLOW_FAILURE_PAGE_COOLDOWN_SECONDS = 6 * 3600


def why_no_agent(agent_id: str, manifest_dir: Path) -> str:
    """Why a step cannot use the agent, or ""."""
    from robothor.engine.config import _manifest_path, load_agent_config

    broken = "whose manifest does not load"
    try:
        if load_agent_config(agent_id, manifest_dir) is not None:
            return ""
    except Exception as e:  # the schema refuses it, or a value in it cannot be converted
        logger.debug("The manifest of %s does not load: %s", _sanitize(agent_id), _sanitize(e))
        return broken
    path = _manifest_path(manifest_dir, agent_id)
    return broken if path is not None and path.is_file() else "which does not exist"


class WorkflowEngine:
    """Executes declarative multi-step workflows."""

    def __init__(self, config: EngineConfig, runner: AgentRunner) -> None:
        # Not at the top: CI checks manifests with PyYAML alone installed.
        from robothor.engine.workflow_edits import WorkflowEdits
        from robothor.engine.workflow_texts import WorkflowTexts

        self.config: EngineConfig = config
        self.runner: AgentRunner = runner
        #: The definitions in force: what the next run of each workflow uses.
        self._workflows: dict[str, WorkflowDef] = {}
        self._approval_driver: asyncio.Task[dict[str, int]] | None = None
        #: What an admin set: which workflows are paused, and their schedules.
        self.edits = WorkflowEdits(config.workspace)
        #: What an admin wrote in place of a shipped file.
        self.texts = WorkflowTexts(self)
        self._consecutive_failures: dict[tuple[str, str], int] = {}
        self._last_failure_page_at: dict[tuple[str, str], float] = {}

    @property
    def _rate_slots(self) -> dict[str, float]:
        """Run id -> the limiter slot its first tool call was given before the
        run started (execute(rate_slot=...)), until that call takes it."""
        slots: dict[str, float] = self.__dict__.setdefault("_rate_slot_map", {})
        return slots

    def load_workflows(self, workflow_dir: Path) -> int:
        """Load all workflow YAML files from a directory, and what an admin set for them."""
        self.edits.load()
        if not workflow_dir.is_dir():
            logger.warning("Workflow directory not found: %s", workflow_dir)
            return 0

        loaded = 0
        for f in sorted(workflow_dir.glob("*.yaml")):
            try:
                text = f.read_text(encoding="utf-8")
                data = yaml.safe_load(text)
                if data and isinstance(data, dict) and "id" in data:
                    self.texts.load(replace(parse_workflow(data), source=text), f)
                    wf = self._workflows[data["id"]]
                    loaded += 1
                    logger.info("Loaded workflow: %s (%d steps)", wf.id, len(wf.steps))
                    self._warn_dangling_agent_refs(wf)
                    self._warn_budget_inversions(wf)
            except Exception as e:
                logger.error("Failed to load workflow %s: %s", f, e)

        logger.info("Loaded %d workflows from %s", loaded, workflow_dir)
        return loaded

    def _warn_dangling_agent_refs(self, wf: WorkflowDef) -> None:
        """Warn when an agent step references an agent_id with no config.

        A dangling reference (agent retired, manifest renamed) otherwise only
        surfaces as a run failure the next time the workflow fires — the
        monthly-goal-review workflow failed silently every month for four
        months this way. Same channel as manifest checks ('Config validation
        [...]') so it lands in the startup log and validation surfaces.
        Warn-only: the workflow still loads.
        """
        for step in wf.steps:
            if step.type != WorkflowStepType.AGENT or not step.agent_id:
                continue
            why = why_no_agent(step.agent_id, self.config.manifest_dir)
            if why:
                logger.warning(
                    "Config validation [workflow:%s]: step '%s' references agent '%s', %s",
                    _sanitize(wf.id),
                    _sanitize(step.id),
                    _sanitize(step.agent_id),
                    why,
                )

    def _warn_budget_inversions(self, wf: WorkflowDef) -> None:
        """Warn when one step's model chain can outspend the whole workflow.

        The sibling of ``manifest_schema._check_stall_budget_vs_llm_timeout``,
        which validates this identical inversion for agent manifests. Nothing
        compared a workflow's ``timeout_seconds`` against the per-call
        allowance of its own steps, so ``email-pipeline`` ran for months with a
        900s budget and a classify step whose four-model chain is allowed
        1,800s — it could only ever finish while the primary answered first
        try, and the day the primary started returning empty completions every
        run died at exactly 900s.

        Same channel and same ladder as the dangling-ref check above: a
        warning on the startup log, and the workflow still loads. A budget
        that is merely optimistic must not take a pipeline offline.
        """
        from robothor.engine.config import load_agent_config

        def _chain(agent_id: str) -> list[str]:
            cfg = load_agent_config(agent_id, self.config.manifest_dir, trigger_type="workflow")
            if cfg is None:
                return []
            # model_fallbacks already carries the instance's last-resort model
            # (config._with_last_resort), which is the 600s local tail that
            # makes the worst case what it is.
            return [cfg.model_primary, *cfg.model_fallbacks]

        try:
            report = workflow_budget.report_step_budgets(wf, _chain)
        except Exception as e:  # pragma: no cover - defensive, load must not fail
            logger.warning("Budget check failed for %s: %s", _sanitize(wf.id), _sanitize(e))
            return

        if not report.agent_steps:
            return
        # Say what was looked at even when nothing was wrong. A silent check
        # and an inert one are indistinguishable otherwise, and on a platform
        # checkout this check IS inert — every agent manifest is gitignored.
        log = logger.warning if report.unresolved else logger.info
        log("Workflow budgets [workflow:%s]: %s", _sanitize(wf.id), _sanitize(report.summary))

        for issue in report.issues:
            logger.warning(
                "Config validation [workflow:%s]: %s",
                _sanitize(wf.id),
                _sanitize(issue.message),
            )

    def get_workflow(self, workflow_id: str) -> WorkflowDef | None:
        """Get a workflow definition by ID."""
        return self._workflows.get(workflow_id)

    def list_workflows(self) -> list[WorkflowDef]:
        """List all loaded workflow definitions."""
        return list(self._workflows.values())

    def get_workflows_for_event(self, stream: str, event_type: str) -> list[WorkflowDef]:
        """Find workflows triggered by a specific event."""
        matches = []
        for wf in self._workflows.values():
            for trigger in wf.triggers:
                if (
                    trigger.type == "hook"
                    and trigger.stream == stream
                    and trigger.event_type == event_type
                ):
                    matches.append(wf)
                    break
        return matches

    def triggers(self, wf: WorkflowDef) -> list[WorkflowTriggerDef]:
        """The workflow's triggers in force: a schedule an admin set takes the
        place of the one in its text."""
        crons = [t for t in wf.triggers if t.type == "cron" and t.cron]
        own = self.edits.schedule(wf.id)
        if own is None or not crons:
            return wf.triggers
        others = [t for t in wf.triggers if t.type != "cron"]
        return [*others, replace(crons[0], cron=own.cron, timezone=own.timezone)]

    def get_workflows_for_cron(self) -> list[tuple[WorkflowDef, WorkflowTriggerDef]]:
        """Find workflows with cron triggers, returning (workflow, trigger) pairs."""
        return [
            (wf, trigger)
            for wf in self._workflows.values()
            for trigger in self.triggers(wf)
            if trigger.type == "cron" and trigger.cron
        ]

    async def execute(
        self,
        workflow_id: str,
        trigger_type: str = "manual",
        trigger_detail: str = "",
        initial_context: dict[str, Any] | None = None,
        correlation_id: str | None = None,
        user_id: str = "",
        user_role: str = "",
        run_id: str | None = None,
        requeue_on_rate_limit: bool = False,
        rate_slot: float | None = None,
        on_start: Callable[[], Awaitable[bool]] | None = None,
    ) -> WorkflowRun:
        """Execute a workflow by ID under an explicit caller identity.

        Cron, hook and agent executions are trusted Engine workloads and
        receive a narrow, auditable service identity when no user is given.
        Interactive/manual callers must propagate their verified user
        identity; a missing identity fails closed outside the explicit
        loopback development mode.

        ``run_id`` lets a caller that starts the run in the background name it
        up front, so it can report the id before the run finishes.

        ``requeue_on_rate_limit`` says the caller will requeue the event when
        the tool-call rate limit would block the first step, so the run is
        deferred (``skipped``, ``rate_limited``) before it is recorded instead
        of waiting in place.

        ``rate_slot`` is a limiter slot the caller already reserved for the
        first step's tool call (:meth:`reserve_first_step`); the call takes
        it over instead of asking the limiter again. The hook backlog
        (``robothor.engine.workflow_backlog``) passes it. A run that does not
        start leaves the slot with the caller, to release.

        A paused workflow starts no run, whoever asks (:meth:`_paused_run`). A run
        in progress is not touched, and neither is one that waits for an approval.
        The run keeps the definition it starts with, whatever an admin saves
        meanwhile.

        ``on_start`` is awaited once the run holds its lane slot, right before
        its first step. Returning False means the run must not start (another
        engine already started this event's run): it ends ``skipped`` with no
        step run. The hook backlog uses it to claim an event at the moment its
        run starts, so a run that has started is never started again.
        """
        from robothor.engine.dedup import release

        await self.texts.refresh(workflow_id)
        wf = self._workflows.get(workflow_id)
        if not wf:
            run = WorkflowRun(
                workflow_id=workflow_id,
                user_id=user_id,
                user_role=user_role,
                status=RunStatus.FAILED,
                error_message=f"Workflow not found: {workflow_id}",
            )
            return run

        identity = self._resolve_identity(
            workflow_id, trigger_type, trigger_detail, user_id, user_role
        )
        if isinstance(identity, WorkflowRun):
            return identity
        effective_user_id, effective_user_role = identity

        paused = await self._paused_run(workflow_id, trigger_type, trigger_detail, *identity)
        if paused is not None:
            return paused

        key = render_concurrency_key(wf.concurrency_key, {"steps": {}, **(initial_context or {})})
        if wf.concurrency_key and key is None:
            return self._unkeyed_run(
                wf,
                trigger_type=trigger_type,
                trigger_detail=trigger_detail,
                correlation_id=correlation_id,
                user_id=effective_user_id,
                user_role=effective_user_role,
                run_id=run_id,
                context=initial_context,
            )

        refused = await self._admit_or_defer(
            wf,
            key=key,
            trigger_type=trigger_type,
            trigger_detail=trigger_detail,
            user_id=effective_user_id,
            user_role=effective_user_role,
            requeue_on_rate_limit=requeue_on_rate_limit,
        )
        if refused is not None:
            return refused
        dedup_key = _run_lock_key(wf, key)  # None: a concurrent run holds no lock

        run = self._new_run(
            wf,
            trigger_type=trigger_type,
            trigger_detail=trigger_detail,
            correlation_id=correlation_id,
            user_id=effective_user_id,
            user_role=effective_user_role,
            run_id=run_id,
            context=initial_context,
            rate_slot=rate_slot,
            require_receipt=on_start is not None,
        )
        try:
            if run.start_unrecorded:
                return run
            logger.info(
                "Workflow started: %s (trigger=%s, run=%s)",
                _sanitize(workflow_id),
                _sanitize(trigger_type),
                run.id,
            )
            uncertain_wait = None
            try:
                # The lane slot before the clock: queue time is not run time. A
                # concurrent or keyed workflow's runs overlap by design: their own lane.
                async with run_slot(Lane.HOOKS if _overlaps(wf) else Lane.BACKGROUND):
                    if await self._may_start(run, on_start):
                        wf = run.definition = self._as_it_starts(wf)
                        _begin_approval_evidence(run, wf)
                        self._mark_run_running(run)
                        with workflow_budget.workflow_deadline(workflow_id, wf.timeout_seconds):
                            async with asyncio.timeout(wf.timeout_seconds):
                                await self._execute_steps(run, wf)
            except TimeoutError:
                if run.status == RunStatus.AWAITING_APPROVAL or run.approval_checkpoint_unverified:
                    return run
                run.status = RunStatus.TIMEOUT
                run.error_message = self._timeout_message(run, wf)
                self._close_orphan_steps(run, run.error_message)
                logger.warning("Workflow %s timed out", _sanitize(workflow_id))
            except asyncio.CancelledError:
                if (
                    run.status != RunStatus.AWAITING_APPROVAL
                    and not run.approval_checkpoint_unverified
                ):
                    self._cancel_running_workflow(run)
                raise
            except _UncertainApprovalCheckpointError as e:
                uncertain_wait = e
                run.status = RunStatus.FAILED
                run.error_message = str(e)
                logger.warning("Workflow %s has an uncertain approval checkpoint", run.id)
            except Exception as e:
                run.status = RunStatus.FAILED
                run.error_message = str(e)
                logger.error(
                    "Workflow %s failed: %s",
                    _sanitize(workflow_id),
                    _sanitize(e),
                    exc_info=True,
                )

            # A suspended run has not finished. Stamping completed_at here
            # would put a completion time on a run that is still waiting, and
            # every duration/throughput query downstream would read the wait
            # as work.
            if run.status == RunStatus.AWAITING_APPROVAL:
                logger.info(
                    "Workflow suspended: %s run=%s awaiting approval",
                    _sanitize(workflow_id),
                    run.id,
                )
                return run

            self._finalize_status(run, wf)
            if not await self._finish_run(run, uncertain_wait):
                return run

            logger.info(
                "Workflow complete: %s status=%s duration=%dms steps=%d",
                _sanitize(workflow_id),
                run.status.value,
                run.duration_ms,
                len(run.step_results),
            )

            self._count_outcome(run)
            return run
        finally:
            # A slot the first call never took (the run ended first) stays
            # counted: the run was admitted on it.
            self._rate_slots.pop(run.id, None)
            if dedup_key is not None:
                await release(dedup_key)

    def _cancel_running_workflow(self, run: WorkflowRun) -> None:
        # Engine shutdown/restart cancelled this task mid-run. Without
        # this finalizer the DB row stays 'running' forever (the 2026-08
        # diagnosis found 29 immortal orphans, oldest 171 days old).
        # Persist a terminal status, then re-raise so cancellation
        # propagates normally.
        run.status = RunStatus.CANCELLED
        run.error_message = "Cancelled: engine shutdown mid-run"
        run.completed_at = datetime.now(UTC)
        if run.started_at:
            run.duration_ms = int((run.completed_at - run.started_at).total_seconds() * 1000)
        self._close_orphan_steps(run, run.error_message)
        self._persist_run_end(run)
        logger.warning(
            "Workflow %s cancelled mid-run (engine shutdown), run=%s",
            _sanitize(run.workflow_id),
            run.id,
        )

    async def _paused_run(
        self,
        workflow_id: str,
        trigger_type: str,
        trigger_detail: str,
        user_id: str,
        user_role: str,
    ) -> WorkflowRun | None:
        """What a paused workflow answers instead of running: a ``skipped`` run
        marked ``paused``, with the reason, that is not recorded. None: it is not
        paused."""
        paused = await self.edits.pause_of(workflow_id)
        if paused is None:
            return None
        logger.info(
            "Workflow %s is paused, not started (trigger=%s)",
            _sanitize(workflow_id),
            _sanitize(trigger_type),
        )
        return WorkflowRun(
            workflow_id=workflow_id,
            tenant_id=self.config.tenant_id,
            user_id=user_id,
            user_role=user_role,
            trigger_type=trigger_type,
            trigger_detail=trigger_detail,
            status=RunStatus.SKIPPED,
            error_message=paused.why(),
            paused=True,
        )

    async def _may_start(
        self, run: WorkflowRun, on_start: Callable[[], Awaitable[bool]] | None
    ) -> bool:
        """Whether the run, which holds its lane slot now, does its first step.

        Not if the workflow was paused while it waited, nor if ``on_start`` says
        that this event's run was started before: it is ``skipped``, with why.
        """
        paused = await self.edits.pause_of(run.workflow_id)
        if paused is not None:
            run.error_message, run.paused = paused.why(), True
        elif on_start is not None and not await on_start():
            run.error_message = "Skipped: this event's run was already started"
        else:
            return True
        run.status = RunStatus.SKIPPED
        return False

    def _as_it_starts(self, wf: WorkflowDef) -> WorkflowDef:
        """The definition for a run that holds its lane slot now: an edit saved while
        it waited, unless that says otherwise which runs may overlap; the run was let
        in on what ``wf`` says about it."""
        now = self._workflows.get(wf.id, wf)
        same = (now.concurrent, now.concurrency_key) == (wf.concurrent, wf.concurrency_key)
        return now if same else wf

    def _count_outcome(self, run: WorkflowRun) -> None:
        """Cron pipelines run unattended — track consecutive failures so
        transient single-run glitches log as warnings while repeated
        failures escalate to a plain-English critical page."""
        if run.status == RunStatus.COMPLETED:
            self._record_run_success(
                run.workflow_id,
                tenant_id=run.tenant_id,
                trigger_type=run.trigger_type,
            )
        elif run.trigger_type == "cron" and run.status in (
            RunStatus.FAILED,
            RunStatus.TIMEOUT,
        ):
            self._notify_run_failure(run)

    def _resolve_identity(
        self,
        workflow_id: str,
        trigger_type: str,
        trigger_detail: str,
        user_id: str,
        user_role: str,
    ) -> tuple[str, str] | WorkflowRun:
        """The identity a run executes under, or the failed run that refuses it.

        Cron, hook and agent runs get ``service:workflow:<id>`` when no user is
        given. Any other caller must bring a verified identity, except in the
        explicit loopback development mode.
        """
        effective_user_id = user_id
        effective_user_role = user_role
        if trigger_type in {"cron", "hook", "agent"}:
            effective_user_id = effective_user_id or f"service:workflow:{workflow_id}"
            effective_user_role = effective_user_role or "service"
        elif not effective_user_id or not effective_user_role:
            import os

            from robothor.auth.runtime import auth_required

            bind_host = os.environ.get("ROBOTHOR_ENGINE_HOST", "127.0.0.1")
            if not auth_required(bind_host=bind_host):
                effective_user_id = effective_user_id or "loopback-development-operator"
                effective_user_role = effective_user_role or "owner"
            else:
                logger.warning(
                    "Rejected workflow without verified identity: workflow=%s trigger=%s",
                    _sanitize(workflow_id),
                    _sanitize(trigger_type),
                )
                return WorkflowRun(
                    workflow_id=workflow_id,
                    tenant_id=self.config.tenant_id,
                    trigger_type=trigger_type,
                    trigger_detail=trigger_detail,
                    user_id=effective_user_id,
                    user_role=effective_user_role,
                    status=RunStatus.FAILED,
                    error_message="Authentication identity required for workflow execution",
                )
        return effective_user_id, effective_user_role

    def _new_run(
        self,
        wf: WorkflowDef,
        *,
        trigger_type: str,
        trigger_detail: str,
        correlation_id: str | None,
        user_id: str,
        user_role: str,
        run_id: str | None,
        context: dict[str, Any] | None,
        rate_slot: float | None = None,
        require_receipt: bool = False,
    ) -> WorkflowRun:
        """A new run of ``wf``, pending, recorded in the database."""
        run = WorkflowRun(
            workflow_id=wf.id,
            tenant_id=self.config.tenant_id,
            user_id=user_id,
            user_role=user_role,
            trigger_type=trigger_type,
            trigger_detail=trigger_detail,
            correlation_id=correlation_id,
            # Pending, with no start time, until the lane slot is taken: a
            # queued run is not running, and the stuck-run alert, the reaper
            # and duration_ms all read `running` and started_at.
            status=RunStatus.PENDING,
            context={"steps": {}, **(context or {})},
            definition=wf,
        )
        if run_id:
            run.id = run_id
        if rate_slot is not None:
            self._rate_slots[run.id] = rate_slot
        # Source receipts and service roles can only be issued by the host.
        run.context.pop("_resume", None)
        recorded = self._persist_run_start(run, wf)
        if require_receipt and recorded is False:
            # The queued event has not been claimed. Leave it for a later
            # attempt without dispatching a step whose run has no receipt.
            run.status = RunStatus.SKIPPED
            run.start_unrecorded = True
            run.error_message = "Workflow run start was not recorded; no step was dispatched"
        return run

    def _unkeyed_run(
        self,
        wf: WorkflowDef,
        *,
        trigger_type: str,
        trigger_detail: str,
        correlation_id: str | None,
        user_id: str,
        user_role: str,
        run_id: str | None,
        context: dict[str, Any] | None,
    ) -> WorkflowRun:
        """The failed, recorded run of an event whose ``concurrency_key`` has no value.

        Never a fallback to some shared key: the run could then wait behind,
        or overlap with, runs it has nothing to do with.
        """
        now = datetime.now(UTC)
        run = self._new_run(
            wf,
            trigger_type=trigger_type,
            trigger_detail=trigger_detail,
            correlation_id=correlation_id,
            user_id=user_id,
            user_role=user_role,
            run_id=run_id,
            context=context,
        )
        run.status = RunStatus.FAILED
        run.error_message = (
            f"concurrency_key {wf.concurrency_key!r} did not render to a value for this run"
        )
        run.started_at = run.started_at or now
        run.completed_at = now
        self._persist_run_end(run)
        logger.warning(
            "Workflow %s not run: %s (trigger=%s)",
            _sanitize(wf.id),
            run.error_message,
            _sanitize(trigger_detail),
        )
        return run

    async def _admit_or_defer(
        self,
        wf: WorkflowDef,
        *,
        key: str | None = None,
        trigger_type: str,
        trigger_detail: str,
        user_id: str,
        user_role: str,
        requeue_on_rate_limit: bool,
    ) -> WorkflowRun | None:
        """Take the workflow's run lock, or say why this run will not start.

        Returns None with the lock held, or an unrecorded ``skipped`` run with
        the lock free: the workflow is already running, or (for a caller that
        requeues) the tool-call rate limit would block its first step. A
        concurrent workflow takes no lock and is never already running.
        """
        from robothor.engine.dedup import release, try_acquire

        # Prevent concurrent runs of the same workflow (of the same key, for a
        # keyed workflow), unless its trigger allows them.
        dedup_key = _run_lock_key(wf, key)
        if dedup_key is not None and not await try_acquire(dedup_key):
            logger.info(
                "Workflow %s already running, skipping duplicate",
                _sanitize(wf.id),
            )
            return WorkflowRun(
                workflow_id=wf.id,
                tenant_id=self.config.tenant_id,
                user_id=user_id,
                user_role=user_role,
                trigger_type=trigger_type,
                trigger_detail=trigger_detail,
                status=RunStatus.SKIPPED,
                error_message="Skipped: workflow already running",
            )

        # A run whose first step the tool-call rate limit would block is
        # deferred before anything is recorded when its caller requeues it
        # (requeue_on_rate_limit): a deferral is a log line, not a
        # workflow_runs row. The hook backlog does not use this; it waits for
        # the limiter before it calls execute (robothor.engine.workflow_backlog). Busy
        # is checked first, so a busy workflow keeps its trigger's own busy
        # handling (requeue_if_busy) whatever the window holds.
        if requeue_on_rate_limit and self._first_step_rate_limited(wf):
            if dedup_key is not None:
                await release(dedup_key)
            logger.debug(
                "Workflow %s deferred: tool-call rate limit reached at first step %s (%s)",
                _sanitize(wf.id),
                wf.steps[0].id,
                _sanitize(trigger_detail),
            )
            return WorkflowRun(
                workflow_id=wf.id,
                tenant_id=self.config.tenant_id,
                user_id=user_id,
                user_role=user_role,
                trigger_type=trigger_type,
                trigger_detail=trigger_detail,
                status=RunStatus.SKIPPED,
                error_message=f"Deferred: tool-call rate limit reached at step '{wf.steps[0].id}'",
                rate_limited=True,
            )
        return None

    @staticmethod
    def first_step_is_tool(wf: WorkflowDef) -> bool:
        """Whether the run's first step is a tool call, so the limiter gates its start."""
        return bool(wf.steps) and wf.steps[0].type == WorkflowStepType.TOOL

    def first_step_rate_wait(self, wf: WorkflowDef) -> float:
        """Seconds until the limiter would admit the workflow's first tool call (0: now)."""
        if not self.first_step_is_tool(wf):
            return 0.0
        guardrails = self._workflow_guardrails(wf.rate_limit_per_minute)
        return float(guardrails.rate_slot_wait(f"workflow:{wf.id}"))

    def first_step_free_slots(self, wf: WorkflowDef) -> int | None:
        """Runs the limiter would let start right now; None when it does not gate the start."""
        if not self.first_step_is_tool(wf):
            return None
        guardrails = self._workflow_guardrails(wf.rate_limit_per_minute)
        free = guardrails.rate_slots_free(f"workflow:{wf.id}")
        return None if free is None else int(free)

    def reserve_first_step(self, wf: WorkflowDef) -> float | None:
        """Take the limiter slot for a run's first tool call now; pass it as ``rate_slot``."""
        if not self.first_step_is_tool(wf):
            return None
        guardrails = self._workflow_guardrails(wf.rate_limit_per_minute)
        stamp = guardrails.reserve_rate_slot(f"workflow:{wf.id}")
        return None if stamp is None else float(stamp)

    def release_first_step(self, wf: WorkflowDef, stamp: float | None) -> None:
        """Give back a slot :meth:`reserve_first_step` took for a run that did not start."""
        if stamp is not None:
            self._workflow_guardrails(wf.rate_limit_per_minute).release_rate_slot(
                f"workflow:{wf.id}", stamp
            )

    def _first_step_rate_limited(self, wf: WorkflowDef) -> bool:
        """Whether the workflow's first step is a tool call the limiter would block now."""
        if not wf.steps or wf.steps[0].type != WorkflowStepType.TOOL:
            return False
        guardrails = self._workflow_guardrails(wf.rate_limit_per_minute)
        return bool(guardrails.rate_limit_full(f"workflow:{wf.id}"))

    def _timeout_message(self, run: WorkflowRun, wf: WorkflowDef) -> str:
        """Say WHICH step was in flight when the budget expired.

        ``Timed out after 900s`` on its own is what the 2026-09-13 diagnosis
        had to work with: no step rows, no step name, and the answer only
        reachable by joining ``agent_runs`` to ``workflow_runs`` on timestamps.
        The in-flight step id survives its own cancellation in the run context
        precisely so this line can carry it.
        """
        in_flight = run.context.get(IN_FLIGHT_STEP_KEY) or []
        base = f"Timed out after {wf.timeout_seconds}s"
        if not in_flight:
            return base
        named = ", ".join(f"'{s}'" for s in in_flight)
        noun = "step" if len(in_flight) == 1 else "steps"
        return f"{base} ({noun} {named} still in flight)"

    def _finalize_status(self, run: WorkflowRun, wf: WorkflowDef) -> None:
        """Stamp completion time and settle the run's terminal status."""
        run.completed_at = datetime.now(UTC)
        if run.started_at:
            run.duration_ms = int((run.completed_at - run.started_at).total_seconds() * 1000)

        # Set final status if not already failed/timed out
        if run.status == RunStatus.RUNNING:
            _, failed, _ = run.step_counts()
            run.status = RunStatus.FAILED if failed > 0 else RunStatus.COMPLETED

        # A FAILED run that consumed the whole workflow budget was really
        # killed by the deadline. This used to be the ONLY way a workflow
        # timeout surfaced: the runner absorbed the CancelledError that
        # asyncio.timeout delivers and reported a step *failure*, leaving
        # the TimeoutError branch above unreachable for agent steps. The
        # runner now re-raises an outer cancellation, so that branch does
        # fire — this reclassification stays as a backstop for steps that
        # fail for their own reasons right at the deadline.
        if run.status == RunStatus.FAILED and run.duration_ms >= wf.timeout_seconds * 1000:
            last = run.step_results[-1] if run.step_results else None
            in_flight = run.context.get(IN_FLIGHT_STEP_KEY) or ["unknown"]
            last_step = last.step_id if last else ", ".join(in_flight)
            last_error = (last.error_message if last else None) or run.error_message or ""
            run.status = RunStatus.TIMEOUT
            run.error_message = (
                f"Timed out after {wf.timeout_seconds}s "
                f"(step '{last_step}' cancelled: {last_error})"
            )
            self._close_orphan_steps(run, run.error_message)
            logger.warning(
                "Workflow %s reclassified failed→timeout (budget %ds exhausted)",
                _sanitize(run.workflow_id),
                wf.timeout_seconds,
            )

    def _record_run_success(
        self,
        workflow_id: str,
        *,
        tenant_id: str | None = None,
        trigger_type: str = "cron",
    ) -> None:
        """Reset the consecutive failure counter after a clean scheduled (cron) run."""
        if trigger_type != "cron":
            return
        tid = tenant_id if tenant_id is not None else self.config.tenant_id
        self._consecutive_failures.pop((tid, workflow_id), None)

    def _notify_run_failure(self, run: WorkflowRun) -> None:
        """Record a failed/timed-out cron workflow run and escalate only on streaks.

        Single transient failures log as ``warning`` and write the durable
        ``workflow_failure`` notification row without paging Telegram. Once the
        same workflow fails ``WORKFLOW_FAILURE_PAGE_THRESHOLD`` times in a row,
        escalates to a plain-English ``critical`` alert subject to
        ``WORKFLOW_FAILURE_PAGE_COOLDOWN_SECONDS`` (6h).
        """
        error = run.error_message or f"status={run.status.value}"
        key = (run.tenant_id, run.workflow_id)
        streak = self._consecutive_failures.get(key, 0) + 1
        self._consecutive_failures[key] = streak

        logger.warning(
            "Workflow '%s' finished %s (%d/%d consecutive failures before paging): %s",
            _sanitize(run.workflow_id),
            run.status.value,
            streak,
            WORKFLOW_FAILURE_PAGE_THRESHOLD,
            _sanitize(error),
        )

        if streak >= WORKFLOW_FAILURE_PAGE_THRESHOLD:
            now = time.monotonic()
            last_paged = self._last_failure_page_at.get(key)
            if last_paged is None or (now - last_paged) >= WORKFLOW_FAILURE_PAGE_COOLDOWN_SECONDS:
                self._last_failure_page_at[key] = now
                plain_body = (
                    f"The scheduled workflow '{run.workflow_id}' has failed {streak} times "
                    f"in a row (latest status: {run.status.value}).\n\n"
                    f"Last error: {error}\n\n"
                    f"Impact: automated work handled by '{run.workflow_id}' is not completing.\n"
                    f"Next step: check recent workflow runs or engine logs for '{run.workflow_id}'."
                )
                try:
                    from robothor.engine.alerts import alert
                    from robothor.engine.task_registry import get_task_registry

                    get_task_registry().spawn(
                        alert(
                            "critical",
                            f"Workflow failing repeatedly: {run.workflow_id}",
                            plain_body,
                            alert_id=f"workflow-failure:{run.workflow_id}",
                            kind="workflow_failure",
                            tenant_id=getattr(run, "tenant_id", ""),
                        ),
                        name=f"workflow-failure-alert:{run.workflow_id}",
                    )
                except Exception as e:
                    logger.error(
                        "Failed to spawn workflow failure alert for %s: %s",
                        _sanitize(run.workflow_id),
                        e,
                    )
            else:
                logger.warning(
                    "Workflow '%s' critical failure page suppressed (inside %ds cooldown)",
                    _sanitize(run.workflow_id),
                    WORKFLOW_FAILURE_PAGE_COOLDOWN_SECONDS,
                )

        try:
            from robothor.crm import dal

            # 'workflow_failure' is allowed by the crm_agent_notifications
            # CHECK constraint since migration 099; the drift test in
            # test_schema_drift.py keeps the write sites and the constraint
            # in lockstep.
            notif_id = dal.send_notification(
                from_agent="engine",
                to_agent="main",
                notification_type="workflow_failure",
                subject=f"Workflow failed: {run.workflow_id}",
                body=(
                    f"Workflow '{run.workflow_id}' finished {run.status.value} "
                    f"(trigger={run.trigger_type}, run={run.id}, "
                    f"duration={run.duration_ms}ms).\n\n{error}"
                ),
                metadata={
                    "kind": "workflow_failure",
                    "workflow_id": run.workflow_id,
                    "run_id": run.id,
                    "status": run.status.value,
                },
                tenant_id=run.tenant_id,
            )
            if not notif_id:
                logger.error(
                    "Workflow failure notification for %s was dropped — the "
                    "briefing fallback is not delivering",
                    _sanitize(run.workflow_id),
                )
        except Exception as e:
            logger.error(
                "Failed to write workflow failure notification for %s: %s",
                _sanitize(run.workflow_id),
                e,
            )

    async def _execute_steps(
        self, run: WorkflowRun, wf: WorkflowDef, start_step_id: str = ""
    ) -> None:
        """Execute workflow steps sequentially with flow control.

        ``start_step_id`` re-enters a suspended run at the step that asked for
        approval. That step is deliberately re-executed rather than skipped:
        it is the only code that knows how to turn a decision into a result,
        and re-running it is safe because the question is idempotent by
        (run, step).
        """
        # Build step index for lookups
        step_index = {s.id: i for i, s in enumerate(wf.steps)}
        current_idx = 0
        if start_step_id:
            if start_step_id not in step_index:
                raise ValueError(
                    f"Cannot resume {run.workflow_id}: step {start_step_id!r} is no longer "
                    "in the workflow definition"
                )
            current_idx = step_index[start_step_id]

        while current_idx < len(wf.steps):
            step = wf.steps[current_idx]

            result = await self._execute_step(step, run, wf)

            # Retry failed steps per step.retry_count (backoff 60s, then
            # 300s). The surrounding asyncio.timeout still bounds the total
            # budget, so retries can never outlive the workflow deadline.
            attempt = 0
            while result.status == WorkflowStepStatus.FAILED and attempt < step.retry_count:
                delay = _retry_delay(attempt)
                logger.warning(
                    "Step %s failed (attempt %d/%d) — retrying in %ds: %s",
                    step.id,
                    attempt + 1,
                    step.retry_count + 1,
                    delay,
                    result.error_message,
                )
                await asyncio.sleep(delay)
                attempt += 1
                result = await self._execute_step(step, run, wf)

            run.step_results.append(result)
            approval = None
            if result.status == WorkflowStepStatus.WAITING:
                approval = (
                    step,
                    _render_template(step.prompt, run.context),
                    self._approval_detail(step, run),
                    step.approval_timeout_hours,
                )

            # Store result in context for template rendering
            run.context["steps"][step.id] = {
                "status": result.status.value,
                "output_text": result.output_text or "",
                "tool_output": result.tool_output,
                "condition_branch": result.condition_branch,
                "agent_run_id": result.agent_run_id,
                "mode": result.mode,
            }

            if approval is not None:
                run.context["_resume_step"] = step.id
                if wf.source:
                    run.context[STARTED_WITH_KEY] = wf.source
                await self._commit_approval_wait(run, result, approval)
                return

            self._persist_step(run, result)

            # A rejection is not a failure. The operator was asked, answered
            # no, and the run stopped doing what they declined — that is the
            # control working. Marking it FAILED would page them about their
            # own decision, which is how a useful prompt gets muted.
            # Only an approval step can reject: another step's tool_output is
            # data (a tool result, a parsed agent answer), never this signal.
            rejection = (result.tool_output or {}).get("approval_rejected")
            if rejection and step.type == WorkflowStepType.APPROVAL:
                run.status = RunStatus.CANCELLED
                run.error_message = (
                    f"Step '{step.id}' rejected by {rejection.get('decided_by', 'operator')}"
                    + (f": {rejection['note']}" if rejection.get("note") else "")
                )
                return

            # The workflow's own budget expired inside this step. Nothing later
            # can run — the budget the next step would spend is the one that
            # just ran out — and the step's message is the best account of what
            # happened, so it becomes the run's.
            if result.status == WorkflowStepStatus.TIMEOUT:
                run.status = RunStatus.TIMEOUT
                run.error_message = result.error_message
                return

            # Handle failure
            if result.status == WorkflowStepStatus.FAILED:
                if step.on_failure == "abort":
                    run.error_message = f"Step '{step.id}' failed: {result.error_message}"
                    run.status = RunStatus.FAILED
                    return
                if step.on_failure == "skip":
                    result.status = WorkflowStepStatus.SKIPPED
                    # Continue to next step

            # Determine next step
            if result.condition_branch and result.condition_branch in step_index:
                # Condition branch — jump to target
                current_idx = step_index[result.condition_branch]
            elif step.next and step.next in step_index:
                # Explicit next step
                current_idx = step_index[step.next]
            else:
                # Sequential
                current_idx += 1

            # A terminal rejection or expired question has already returned.
            # Before following a branch, recheck the exact evidence it could use.
            if start_step_id == step.id and step.type == WorkflowStepType.APPROVAL:
                start_step_id = ""
                if current_idx < len(wf.steps):
                    await self._check_approval_continuation(run, wf, result, current_idx)
                run.context.pop("_resume_step", None)
                run.context.pop(STARTED_WITH_KEY, None)

            # Everything else gets its turn between two steps. Steps that go back to
            # an earlier one and never wait would otherwise keep the engine from
            # looking at the run's time limit, a pause, the health check or a stop.
            if current_idx < len(wf.steps):
                await asyncio.sleep(0)

    async def _execute_parallel(
        self, step: WorkflowStepDef, run: WorkflowRun, wf: WorkflowDef
    ) -> WorkflowStepResult:
        """Fan out the step's branches concurrently and join.

        Every branch is a full step whose result lands in
        ``run.context["steps"][branch.id]`` exactly like a top-level step's, so
        later steps template on branch outputs with no new syntax. Branch
        retries honor each branch's own ``retry_count`` (same backoff as the
        top-level loop); the surrounding workflow ``asyncio.timeout`` still
        bounds the total budget.

        The join is all-or-nothing by status: the parallel step COMPLETES only
        when every branch completed (or was skipped by its own on_failure);
        one failed branch fails the join, and the parallel step's own
        ``on_failure`` then decides abort-vs-skip at the top level — the same
        contract every other step follows. A failed sibling never cancels the
        other branches mid-flight: their results are still recorded, because a
        half-done fan-out with missing context entries is harder to reason
        about than a completed one with one failure in it.
        """
        result = WorkflowStepResult(
            step_id=step.id,
            step_type=step.type,
            status=WorkflowStepStatus.RUNNING,
            started_at=datetime.now(UTC),
        )

        semaphore = asyncio.Semaphore(step.max_concurrent) if step.max_concurrent > 0 else None

        async def run_branch(branch: WorkflowStepDef) -> WorkflowStepResult:
            async def once() -> WorkflowStepResult:
                if semaphore is None:
                    return await self._execute_single_step(branch, run, wf)
                async with semaphore:
                    return await self._execute_single_step(branch, run, wf)

            branch_result = await once()
            attempt = 0
            while (
                branch_result.status == WorkflowStepStatus.FAILED and attempt < branch.retry_count
            ):
                delay = _retry_delay(attempt)
                logger.warning(
                    "Parallel branch %s failed (attempt %d/%d) — retrying in %ds: %s",
                    branch.id,
                    attempt + 1,
                    branch.retry_count + 1,
                    delay,
                    branch_result.error_message,
                )
                await asyncio.sleep(delay)
                attempt += 1
                branch_result = await once()
            if branch_result.status == WorkflowStepStatus.FAILED and branch.on_failure == "skip":
                branch_result.status = WorkflowStepStatus.SKIPPED
            return branch_result

        branch_results = await asyncio.gather(*(run_branch(b) for b in step.parallel_steps))

        failed = []
        for branch, branch_result in zip(step.parallel_steps, branch_results, strict=True):
            run.step_results.append(branch_result)
            run.context["steps"][branch.id] = {
                "status": branch_result.status.value,
                "output_text": branch_result.output_text or "",
                "tool_output": branch_result.tool_output,
                "condition_branch": branch_result.condition_branch,
                "agent_run_id": branch_result.agent_run_id,
                "mode": branch_result.mode,
            }
            self._persist_step(run, branch_result)
            if branch_result.status == WorkflowStepStatus.FAILED:
                failed.append(branch.id)

        result.completed_at = datetime.now(UTC)
        if failed:
            result.status = WorkflowStepStatus.FAILED
            result.error_message = (
                f"{len(failed)} of {len(step.parallel_steps)} parallel branch(es) "
                f"failed: {', '.join(failed)}"
            )
            if step.on_failure == "skip":
                # The top-level loop will recast THIS result to SKIPPED and
                # continue — the same object-mutation contract every step
                # follows. The absorbed branch failures must be recast too:
                # the run finalizer counts ANY FAILED row in step_results, so
                # an honest-but-absorbed branch failure would fail the whole
                # run the operator explicitly chose to continue. The
                # error_message stays on the branch row — skip absorbs the
                # failure, it does not erase the evidence.
                for branch_result in branch_results:
                    if branch_result.status == WorkflowStepStatus.FAILED:
                        branch_result.status = WorkflowStepStatus.SKIPPED
                        run.context["steps"][branch_result.step_id]["status"] = (
                            WorkflowStepStatus.SKIPPED.value
                        )
        else:
            result.status = WorkflowStepStatus.COMPLETED
            result.output_text = f"{len(step.parallel_steps)} branch(es) completed"
        return result

    async def _execute_step(
        self, step: WorkflowStepDef, run: WorkflowRun, wf: WorkflowDef
    ) -> WorkflowStepResult:
        """Execute a single workflow step, including parallel fan-out."""
        if step.type == WorkflowStepType.PARALLEL:
            return await self._execute_parallel(step, run, wf)
        return await self._execute_single_step(step, run, wf)

    async def _execute_single_step(
        self, step: WorkflowStepDef, run: WorkflowRun, wf: WorkflowDef
    ) -> WorkflowStepResult:
        """Execute one non-parallel step."""
        result = WorkflowStepResult(
            step_id=step.id,
            step_type=step.type,
            status=WorkflowStepStatus.RUNNING,
            started_at=datetime.now(UTC),
        )

        start = time.monotonic()
        # Visible while it runs, both in the DB and in the run's own context —
        # the timeout finalizer reads the latter to name the step(s) that were
        # in flight when the budget expired.
        dispatched = run.context.setdefault(DISPATCHED_STEPS_KEY, [])
        redispatch = step.id in dispatched
        if not redispatch:
            dispatched.append(step.id)
        if step.type == WorkflowStepType.TOOL:
            # Known before dispatch, so the running row already says what the
            # step was asked to do — even if it never returns.
            result.tool_name = step.tool_name
            # A definition that cannot render is left to _run_tool_step, which
            # renders again inside the step's try and so fails the step.
            with contextlib.suppress(Exception):
                result.tool_input = self._render_tool_args(step, run)
        self._persist_step_start(run, result, redispatch=redispatch)
        run.context.setdefault(IN_FLIGHT_STEP_KEY, []).append(step.id)

        try:
            # Inside this scope the step's LLM chain walk is clamped to what is
            # left of the WORKFLOW's budget, so one slow model can no longer
            # spend the whole run (workflow_budget.bound_call_timeout).
            from robothor.engine.workflow_guidance import capture_skill

            with (
                workflow_budget.step_scope(step.id),
                capture_skill(step, _evidence_marker(run)),
            ):
                if step.type == WorkflowStepType.AGENT:
                    await self._run_agent_step(step, run, result)
                elif step.type == WorkflowStepType.TOOL:
                    await self._run_tool_step(step, run, result)
                elif step.type == WorkflowStepType.CONDITION:
                    self._run_condition_step(step, run, result)
                elif step.type == WorkflowStepType.TRANSFORM:
                    self._run_transform_step(step, run, result)
                elif step.type == WorkflowStepType.APPROVAL:
                    await self._run_approval_step(step, run, result)
                elif step.type == WorkflowStepType.LLM:
                    from robothor.engine.workflow_llm import run_llm_step

                    await run_llm_step(step, run.context, result, _render_template)
                elif step.type == WorkflowStepType.CLASSIFY:
                    from robothor.engine.workflow_llm import run_classify_step

                    await run_classify_step(step, run.context, result, _render_template)
                elif step.type == WorkflowStepType.NOOP:
                    result.status = WorkflowStepStatus.COMPLETED
        except workflow_budget.WorkflowDeadlineError as e:
            # NOT a step failure: the step was healthy and the workflow ran out
            # of budget underneath it. Recording it as FAILED is how the whole
            # diagnosis ended up reading "Circuit-breaker hard timeout (3600s)"
            # — a ceiling nothing in this run ever reached.
            result.status = WorkflowStepStatus.TIMEOUT
            result.error_message = str(e)
            logger.warning("Step %s stopped by the workflow budget: %s", step.id, _sanitize(e))
        except Exception as e:
            result.status = WorkflowStepStatus.FAILED
            result.error_message = str(e)
            logger.error("Step %s failed: %s", step.id, e, exc_info=True)

        # Deliberately NOT in a `finally`. A step killed by the workflow
        # DEADLINE is caught above and names itself, so it no longer needs the
        # key — but a true `CancelledError` (engine shutdown) still unwinds
        # straight past here, and for that one this id is the only record of
        # which step was in flight. Removing only THIS step's id, rather than
        # clearing the key, is what keeps a fast parallel branch from erasing a
        # slow sibling that is still running.
        with contextlib.suppress(ValueError):
            run.context.get(IN_FLIGHT_STEP_KEY, []).remove(step.id)

        result.duration_ms = int((time.monotonic() - start) * 1000)
        result.completed_at = datetime.now(UTC)

        logger.info(
            "Step %s: %s status=%s duration=%dms",
            step.id,
            step.type.value,
            result.status.value,
            result.duration_ms,
        )

        return result

    async def _run_agent_step(
        self, step: WorkflowStepDef, run: WorkflowRun, result: WorkflowStepResult
    ) -> None:
        """Execute an agent step via runner.execute()."""
        from robothor.engine.config import load_agent_config_or_reason
        from robothor.engine.dedup import release
        from robothor.engine.delivery import deliver
        from robothor.engine.json_utils import parse_sole_json_object

        # `_or_reason`: a refused manifest is a FAILED step with a reason the
        # run report can show, not a raise out of the workflow engine.
        agent_config, reason = load_agent_config_or_reason(
            step.agent_id, self.config.manifest_dir, "workflow step", trigger_type="workflow"
        )
        if not agent_config:
            result.status = WorkflowStepStatus.FAILED
            result.error_message = reason
            return

        # Prevent overlap with cron-triggered or other workflow-triggered runs.
        # One instance by default; an isolated agent may allow more. A busy
        # agent is waited for, never skipped: a skipped step would let the
        # run read completed with the agent's work not done.
        waited = time.monotonic()
        held = await self._acquire_agent_instance(
            step, run, isolated=agent_config.session_target == "isolated"
        )
        if held is None:
            result.status = WorkflowStepStatus.FAILED
            result.error_message = (
                f"Agent {step.agent_id} busy: still running after "
                f"{time.monotonic() - waited:.0f}s of waiting, inside the workflow deadline"
            )
            logger.warning(
                "Workflow %s step %s failed: %s",
                _sanitize(run.workflow_id),
                step.id,
                result.error_message,
            )
            return

        try:
            # Render message template — warmup handled centrally by runner.execute()
            message = _render_template(step.message, run.context)

            marker = _evidence_marker(run)
            if marker:
                from robothor.engine.workflow_guidance import standing_version

                marker.setdefault("standing", {})[step.id] = await asyncio.to_thread(
                    standing_version, run.tenant_id, agent_config, self.config.workspace
                )
            agent_run = await self.runner.execute(
                agent_id=step.agent_id,
                message=message,
                trigger_type=TriggerType.WORKFLOW,
                trigger_detail=f"workflow:{run.workflow_id}:{step.id}",
                correlation_id=run.correlation_id or run.id,
                agent_config=agent_config,
                tenant_id=run.tenant_id,
                user_id=run.user_id,
                user_role=run.user_role,
            )

            if marker:
                from robothor.engine.workflow_resume import observed_agent_memory

                marker.setdefault("agent_memory", {})[step.id] = observed_agent_memory(agent_run)

            # Deliver agent output (delivery.py now handles its own DB persistence)
            await deliver(agent_config, agent_run)

            result.agent_run_id = agent_run.id
            result.output_text = agent_run.output_text
            result.mode = getattr(agent_run, "agent_mode", "") or None
            # An answer that is exactly one JSON object is also readable field
            # by field: {{ steps.<id>.tool_output.<field> }}. Anything else
            # leaves tool_output unset. Persisted under the step-output cap;
            # NULs dropped so the run's JSONB context stays writable.
            result.tool_output = _jsonb_safe(parse_sole_json_object(agent_run.output_text or ""))

            if agent_run.status.value == "completed":
                result.status = WorkflowStepStatus.COMPLETED
            else:
                result.status = WorkflowStepStatus.FAILED
                result.error_message = agent_run.error_message or agent_run.status.value
        finally:
            await release(held)

    async def _acquire_agent_instance(
        self, step: WorkflowStepDef, run: WorkflowRun, *, isolated: bool = True
    ) -> str | None:
        """Take the lock the step's agent runs under; None when it stayed busy.

        In a workflow with a ``concurrency_key`` the step of an ``isolated``
        agent takes a lock of its own run, the way a sub-agent spawn does: runs
        for different keys then run the agent at once (one run per key is the
        workflow's own lock), and the agent's own lock stays with its cron,
        hook and chat runs. A persistent session is one conversation, so its
        agent is never run for two keys at once.

        Otherwise it takes the agent's own lock, looking again with backoff
        while the agent is busy, until the workflow's
        deadline less :data:`AGENT_BUSY_DEADLINE_MARGIN_SECONDS`, with its
        lane slot given back for the wait.
        """
        from robothor.engine.dedup import release, try_acquire

        wf = run.definition or self._workflows.get(run.workflow_id)
        if wf is not None and wf.concurrency_key and isolated:
            own = f"wfrun:{run.id}:{step.id}:{step.agent_id}"
            return own if await try_acquire(own) else None

        deadline = workflow_budget.current_deadline()
        until = (
            time.monotonic() + deadline.remaining() - AGENT_BUSY_DEADLINE_MARGIN_SECONDS
            if deadline is not None
            else None
        )
        agent = step.agent_id
        if await try_acquire(agent):
            return agent
        # The run's lane slot is given back while it waits: the run holding
        # the agent (a cron run takes the agent's lock before its slot) may be
        # queued for that very slot.
        from robothor.engine.lanes import lend_slot

        pause = AGENT_INSTANCE_WAIT_SECONDS
        held = False
        try:
            async with lend_slot():
                while not (held := await try_acquire(agent)):
                    left = None if until is None else until - time.monotonic()
                    if left is not None and left <= 0:
                        # Out of the lend by an exception: the run does not
                        # queue for its slot again with only the margin left.
                        raise _AgentBusyError
                    await asyncio.sleep(pause if left is None else min(pause, left))
                    pause = min(pause * 2, AGENT_INSTANCE_MAX_WAIT_SECONDS)
        except _AgentBusyError:
            return None
        except BaseException:
            # Cancelled (the deadline, a stop) while queued for the slot again
            # after taking the lock: the caller never sees the lock to free it.
            if held:
                await release(agent)
            raise
        return agent

    def _workflow_guardrails(self, rate_limit_per_minute: int = 0) -> Any:
        """Baseline guardrails for workflow tool steps.

        Workflow YAML steps call tools directly via ``registry.execute`` — they
        have no agent manifest, so they used to bypass guardrails entirely (a
        workflow step could run ``exec``/``git_push``/cold email unguarded;
        audit 2026-05-29). Apply the fleet defaults plus protected-branch
        safety so this path is no longer a hole.

        One engine per rate limit (0 is the fleet default): the workflow's
        own ``rate_limit_per_minute`` stands in for the manifest field a
        workflow does not have. Calls are counted per ``workflow:<id>``, so
        workflows sharing an engine never share a budget.
        """
        engines: dict[int, Any] = self.__dict__.setdefault("_wf_guardrail_engines", {})
        cached = engines.get(rate_limit_per_minute)
        if cached is not None:
            return cached
        from robothor.engine.guardrails import DEFAULT_GUARDRAILS, GuardrailEngine

        policies = [*DEFAULT_GUARDRAILS, "no_main_branch_push"]
        engine = GuardrailEngine(
            enabled_policies=policies,
            workspace=str(self.config.workspace) + "/",
            rate_limit_per_minute=rate_limit_per_minute,
        )
        engines[rate_limit_per_minute] = engine
        return engine

    @staticmethod
    def _render_tool_args(step: WorkflowStepDef, run: WorkflowRun) -> dict[str, Any]:
        """The step's arguments with ``{{ }}`` templates rendered against the run."""
        return {
            k: _render_template(v, run.context) if isinstance(v, str) else v
            for k, v in (step.tool_args or {}).items()
        }

    async def _run_tool_step(
        self, step: WorkflowStepDef, run: WorkflowRun, result: WorkflowStepResult
    ) -> None:
        """Execute a tool step directly via registry."""
        if result.tool_input is None:
            result.tool_name = step.tool_name
            result.tool_input = self._render_tool_args(step, run)
        rendered_args = result.tool_input

        # ── [GUARDRAILS] Pre-execution check (workflow steps are otherwise unguarded) ──
        wf = run.definition or self._workflows.get(run.workflow_id)
        guardrails = self._workflow_guardrails(wf.rate_limit_per_minute if wf else 0)
        # A blocked call is only early. Replaying the event would run every
        # earlier step again, so a step waits in place for the limiter (the
        # workflow deadline bounds the wait). A hook run blocked at its first
        # step never gets here: execute() defers it before it is recorded.
        # A run the hook backlog started already holds its first call's slot
        # (execute(rate_slot=...)): handing it over here means the call is
        # admitted at once, counted once, never waits in place.
        reserved = self._rate_slots.pop(run.id, None)
        if reserved is not None:
            guardrails.release_rate_slot(f"workflow:{run.workflow_id}", reserved)
        wait = _RATE_LIMIT_WAIT_SECONDS
        while True:
            gr = guardrails.check_pre_execution(
                step.tool_name, rendered_args, agent_id=f"workflow:{run.workflow_id}"
            )
            if gr.allowed or gr.guardrail_name != "rate_limit":
                break
            logger.info(
                "Workflow %s step %s rate limited; waiting %ds",
                _sanitize(run.workflow_id),
                step.id,
                wait,
            )
            await asyncio.sleep(wait)
            wait = min(wait * 2, _MAX_RATE_LIMIT_WAIT_SECONDS)
        if not gr.allowed:
            result.status = WorkflowStepStatus.FAILED
            result.error_message = f"Blocked by guardrail ({gr.guardrail_name}): {gr.reason}"
            result.output_text = result.error_message
            return

        from robothor.engine.runtime import ExecutionContext
        from robothor.engine.runtime.current import active_context
        from robothor.engine.runtime.effect_dispatch import (
            scheduled_workflow_call,
            scheduled_workflow_event,
        )
        from robothor.engine.tool_call_log import run_id_scope

        # The handler still receives no AgentRun id. Effect admission alone
        # can use this trusted workflow request after validating the scope.
        scheduled = _scheduled_for_resume(run)
        token = (
            active_context.set(ExecutionContext(run.tenant_id, run.user_id, run.id))
            if scheduled
            else None
        )
        workflow_token = (
            scheduled_workflow_call.set(
                (run.tenant_id, run.user_id, run.id, f"workflow:{run.workflow_id}")
            )
            if scheduled
            else None
        )
        event_token = scheduled_workflow_event.set(
            (step.tool_name, event) if scheduled and (event := _event_call(step, run)) else None
        )
        try:
            marker = _evidence_marker(run)
            if marker is not None:
                from robothor.engine.workflow_resume import note_external_read

                note_external_read(marker, step, rendered_args)
            with run_id_scope(run.id):
                tool_result = await self.runner.registry.execute(
                    step.tool_name,
                    rendered_args,
                    agent_id=f"workflow:{run.workflow_id}",
                    tenant_id=run.tenant_id,
                    workspace=str(self.config.workspace),
                    user_id=run.user_id,
                    user_role=run.user_role,
                    timeout=step.tool_timeout_seconds,
                    trigger_type=str(TriggerType.WORKFLOW),
                    person_driven=False,
                )
        finally:
            scheduled_workflow_event.reset(event_token)
            if workflow_token is not None:
                scheduled_workflow_call.reset(workflow_token)
            if token is not None:
                active_context.reset(token)

        # ── [GUARDRAILS] Post-execution check (secrets in output, etc.) ──
        post = guardrails.check_post_execution(step.tool_name, tool_result)
        if post.action == "warned":
            logger.warning(
                "Workflow %s step %s guardrail warning (%s): %s",
                run.workflow_id,
                step.tool_name,
                post.guardrail_name,
                post.reason,
            )

        result.tool_output = tool_result
        result.output_text = str(tool_result)

        exit_code = tool_result.get("exit_code") if isinstance(tool_result, dict) else None
        if isinstance(tool_result, dict) and tool_result.get("error"):
            result.status = WorkflowStepStatus.FAILED
            result.error_message = str(tool_result["error"])
        elif isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0:
            # exec reports a failed command in exit_code, not in "error". A
            # crashed script is a failed step (then skipped/aborted per
            # on_failure), never "completed".
            stderr = str(tool_result.get("stderr") or "").strip()
            result.status = WorkflowStepStatus.FAILED
            result.error_message = f"exit code {exit_code}" + (
                f": {stderr[-500:]}" if stderr else ""
            )
        else:
            result.status = WorkflowStepStatus.COMPLETED

    def _run_condition_step(
        self, step: WorkflowStepDef, run: WorkflowRun, result: WorkflowStepResult
    ) -> None:
        """Evaluate condition branches."""
        # Render input expression
        input_val = _render_template(step.input_expr, run.context)

        for branch in step.branches:
            if branch.otherwise:
                result.condition_branch = branch.goto
                result.status = WorkflowStepStatus.COMPLETED
                return
            if branch.when and _eval_condition(branch.when, input_val):
                result.condition_branch = branch.goto
                result.status = WorkflowStepStatus.COMPLETED
                return

        # No branch matched — continue sequential
        result.status = WorkflowStepStatus.COMPLETED

    def _run_transform_step(
        self, step: WorkflowStepDef, run: WorkflowRun, result: WorkflowStepResult
    ) -> None:
        """Evaluate transform expression and store result."""
        rendered = _render_template(step.transform_expr, run.context)
        result.output_text = rendered
        result.status = WorkflowStepStatus.COMPLETED

    # ── Approval ───────────────────────────────────────────────────────

    async def resume_run(self, run_id: str) -> WorkflowRun | None:
        """Acquire the execution lane before claiming a decided approval."""
        # A stale sweep or direct request can name a finished run.
        # Recheck after the lane opens before claiming its current step.
        if await asyncio.to_thread(self._load_suspended_run, run_id) is None:
            return None
        async with run_slot(Lane.BACKGROUND):
            return await self._resume_run_with_slot(run_id)

    async def _resume_run_with_slot(self, run_id: str) -> WorkflowRun | None:
        """Re-enter a suspended run at the step that asked for approval.

        Returns None when the run is not resumable — already terminal, its
        workflow no longer loaded, or its resume point gone. Each of those is
        logged rather than raised: the driver sweeps a batch, and one
        unresumable run must not stop the others.
        """
        state = await asyncio.to_thread(self._load_suspended_run, run_id)
        if state is None:
            return None
        run, resume_step_id = state

        wf = self._workflows.get(run.workflow_id)
        if wf is None:
            logger.warning(
                "Cannot resume run %s: workflow %s is not loaded",
                run_id,
                _sanitize(run.workflow_id),
            )
            return None

        from robothor.engine.approvals import begin_continuation

        pickup = asyncio.create_task(
            asyncio.to_thread(self._claim_decided_run, run, resume_step_id)
        )
        try:
            try:
                claim = await asyncio.shield(pickup)
                if claim == "pending":
                    return run
                if claim != "claimed":
                    return None
                if not await asyncio.to_thread(begin_continuation, run, resume_step_id):
                    return None
            except Exception as e:
                logger.warning("Could not admit decided workflow %s: %s", run_id, type(e).__name__)
                await self._return_pickup(run, resume_step_id)
                return None
            return await self._continue_approval(run, resume_step_id, wf)
        except asyncio.CancelledError:
            # A thread can commit after its awaiter is cancelled. Settle that
            # claim before trying to return it. A later wait has a different
            # gate or status and cannot be overwritten by this worker.
            with contextlib.suppress(Exception):
                await asyncio.shield(pickup)
            await self._return_pickup(run, resume_step_id)
            raise

    @staticmethod
    async def _return_pickup(run: WorkflowRun, step_id: str) -> None:
        from robothor.engine.approvals import release_continuation

        if run.approval_claimed_at is None:
            return
        try:
            if await asyncio.to_thread(release_continuation, run, step_id):
                logger.warning(
                    "Approval pickup interrupted for %s. Check workflow pending.", run.id
                )
        except Exception as e:
            logger.warning("Approval release unverified for %s: %s", run.id, type(e).__name__)

    async def _check_approval_continuation(
        self, run: WorkflowRun, wf: WorkflowDef, gate: WorkflowStepResult, next_index: int
    ) -> None:
        """Only a continuation can consume an old result or need a service role."""
        scheduled = _scheduled_for_resume(run)
        if not run.user_role and not _local_only_resume(run, wf, gate.step_id):
            raise ValueError(
                "Workflow service role could not be verified. Check completed actions "
                "before starting a replacement."
            )
        rejected = (gate.tool_output or {}).get("approved") is False
        if (rejected or not scheduled) and all(
            step.type in (WorkflowStepType.TRANSFORM, WorkflowStepType.NOOP)
            and not step.next
            and "{{" not in step.transform_expr
            for step in wf.steps[next_index:]
        ):
            # These steps only emit constants. Keep scheduled approvals
            # subject to the saved-source contract even for a literal reply.
            return
        if run.context.get("_checkpoint_redacted"):
            raise ValueError(
                "Sensitive data was redacted from the checkpoint. "
                "Review completed actions before starting a replacement."
            )
        from robothor.engine.workflow_resume import saved_memory_current

        if not await asyncio.to_thread(saved_memory_current, run, wf, self.config):
            raise ValueError(
                "Saved workflow evidence changed or could not be verified. "
                "Check completed actions and current guidance before restarting."
            )

    async def _continue_approval(
        self, run: WorkflowRun, resume_step_id: str, wf: WorkflowDef
    ) -> WorkflowRun:
        run_id = run.id
        logger.info(
            "Resuming workflow %s at step %s (run=%s)",
            _sanitize(run.workflow_id),
            resume_step_id,
            run_id,
        )
        run.status = RunStatus.RUNNING
        started_with = run.context.get(STARTED_WITH_KEY, "")

        uncertain_wait = None
        try:
            if started_with:
                data = await asyncio.to_thread(yaml.safe_load, started_with)
                wf = replace(parse_workflow(data), source=started_with)
            # A persisted approval names the gate. The ledger claim requires
            # that exact marker. A bare continuation cursor names the next step.
            recorded = run.context.get("_resume_step")
            if wf.id != run.workflow_id or (
                recorded
                and not any(
                    step.id == recorded == resume_step_id and step.type == WorkflowStepType.APPROVAL
                    for step in wf.steps
                )
            ):
                raise ValueError("The saved approval gate could not be verified.")
            run.definition = wf
            # A resumed run gets a fresh budget (the approval wait is not work),
            # and the same deadline its steps' LLM chains must respect.
            with workflow_budget.workflow_deadline(run.workflow_id, wf.timeout_seconds):
                async with asyncio.timeout(wf.timeout_seconds):
                    await self._execute_steps(run, wf, start_step_id=resume_step_id)
        except TimeoutError:
            if run.status == RunStatus.AWAITING_APPROVAL or run.approval_checkpoint_unverified:
                return run
            run.status = RunStatus.TIMEOUT
            run.error_message = f"{self._timeout_message(run, wf)} (resumed)"
            self._close_orphan_steps(run, run.error_message)
        except _UncertainApprovalCheckpointError as e:
            uncertain_wait = e
            run.status = RunStatus.FAILED
            run.error_message = str(e)
            logger.warning("Resumed workflow %s has an uncertain approval checkpoint", run.id)
        except Exception as e:
            run.status = RunStatus.FAILED
            run.error_message = str(e)
            logger.error("Resumed workflow %s failed: %s", _sanitize(run.workflow_id), e)

        # Suspended again — a workflow may hold more than one gate.
        if run.status == RunStatus.AWAITING_APPROVAL:
            return run

        run.context.pop("_resume_step", None)
        run.context.pop(STARTED_WITH_KEY, None)
        run.completed_at = datetime.now(UTC)
        if run.started_at:
            # Wall-clock from the ORIGINAL start, which for an approved run
            # includes the hours a human spent deciding. That is the honest
            # number for "how long did this take", and the per-step durations
            # are where actual compute time lives.
            run.duration_ms = int((run.completed_at - run.started_at).total_seconds() * 1000)
        if run.status == RunStatus.RUNNING:
            _, failed, _ = run.step_counts()
            run.status = RunStatus.FAILED if failed > 0 else RunStatus.COMPLETED

        if not await self._finish_run(run, uncertain_wait):
            return run
        logger.info(
            "Resumed workflow complete: %s status=%s",
            _sanitize(run.workflow_id),
            run.status.value,
        )
        if run.status == RunStatus.COMPLETED:
            self._record_run_success(
                run.workflow_id,
                tenant_id=run.tenant_id,
                trigger_type=run.trigger_type,
            )
        elif run.trigger_type == "cron" and run.status in (RunStatus.FAILED, RunStatus.TIMEOUT):
            self._notify_run_failure(run)
        return run

    def _load_suspended_run(self, run_id: str) -> tuple[WorkflowRun, str] | None:
        """Rebuild a suspended run from the ledger. Sync — called via to_thread."""
        from robothor.db.connection import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """SELECT workflow_id, tenant_id, trigger_type, trigger_detail,
                          correlation_id, status, context, started_at,
                          steps_completed, steps_failed, steps_skipped
                     FROM workflow_runs WHERE id = %s AND tenant_id = %s""",
                (run_id, self.config.tenant_id),
            )
            row = cur.fetchone()
            if row is None:
                logger.warning("Cannot resume run %s: no such run", run_id)
                return None
            if row[5] != RunStatus.AWAITING_APPROVAL.value:
                # Already resumed by a concurrent tick, or cancelled by hand.
                logger.debug("Run %s is %s, not resumable", run_id, row[5])
                return None

            context = row[6] if isinstance(row[6], dict) else json.loads(row[6] or "{}")
            resume_step_id = context.get("_resume_step", "")
            if not resume_step_id:
                logger.warning("Cannot resume run %s: context carries no resume point", run_id)
                return None

            cur.execute(
                """SELECT step_id, step_type, status, started_at,
                          CASE WHEN step_id = %s AND step_type = 'approval' AND status = 'waiting'
                               THEN tool_output END
                     FROM workflow_run_steps WHERE run_id = %s ORDER BY started_at""",
                (resume_step_id, run_id),
            )
            prior = cur.fetchall()

        run = WorkflowRun(
            id=run_id,
            workflow_id=row[0],
            tenant_id=row[1],
            trigger_type=row[2],
            trigger_detail=row[3] or "",
            correlation_id=row[4],
            user_id=f"service:workflow:{row[0]}",
            status=RunStatus.AWAITING_APPROVAL,
            started_at=row[7],
            context=context,
        )
        # Only local schedules had a host-owned context marker before the
        # upgrade. For other triggers, trust only the waiting gate's own row.
        marker = (
            context.get("_resume")
            if _scheduled_for_resume(run)
            else next((step[4] for step in prior if step[4] is not None), None)
        )
        run.user_role = _saved_service_role(marker)
        # Keep the attempt ledger for inspection, including the waiting
        # row used for reconciliation. Count its logical outcomes just once.
        if all(value is not None for value in row[8:11]):
            run.checkpoint_rows = len(prior)
            run.checkpoint_counts = (row[8], row[9], row[10])
        run.step_results = [
            WorkflowStepResult(
                step_id=s[0],
                step_type=WorkflowStepType(s[1]),
                status=WorkflowStepStatus(s[2]),
                started_at=s[3],
            )
            for s in prior
        ]
        return run, resume_step_id

    @staticmethod
    def _claim_decided_run(run: WorkflowRun, step_id: str) -> str:
        """Atomically claim a decided wait, or report a still-pending question."""
        from robothor.db.connection import get_connection
        from robothor.engine.approvals import _UNTOUCHED_DECIDED_GATE_SQL

        expected_context = json.dumps(run.context, default=str)
        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                f"""UPDATE workflow_runs AS r
                   SET status = 'running', resume_claimed_at = clock_timestamp()
                   WHERE r.id = %s AND r.tenant_id = %s AND r.workflow_id = %s
                     AND r.status = 'awaiting_approval'
                     AND r.context = %s::jsonb
                     AND r.context->>'_resume_step' = %s
                     AND EXISTS (
                       SELECT 1 FROM workflow_approvals AS a
                       WHERE a.run_id = r.id AND a.tenant_id = r.tenant_id
                         AND a.workflow_id = r.workflow_id AND a.step_id = %s
                         AND a.status IN ('approved', 'rejected', 'expired')
                         AND {_UNTOUCHED_DECIDED_GATE_SQL}
                     )
                   RETURNING r.resume_claimed_at""",
                (run.id, run.tenant_id, run.workflow_id, expected_context, step_id, step_id),
            )
            token = cur.fetchone()
            if token:
                run.approval_claimed_at = token[0]
                conn.commit()
                return "claimed"
            cur.execute(
                """SELECT r.status, r.context, a.status
                   FROM workflow_runs AS r
                   LEFT JOIN workflow_approvals AS a
                     ON a.run_id = r.id AND a.tenant_id = r.tenant_id
                    AND a.workflow_id = r.workflow_id AND a.step_id = %s
                   WHERE r.id = %s AND r.tenant_id = %s AND r.workflow_id = %s""",
                (step_id, run.id, run.tenant_id, run.workflow_id),
            )
            row = cur.fetchone()
        if (
            row
            and row[0] == RunStatus.AWAITING_APPROVAL.value
            and row[1] == run.context
            and row[2] == "pending"
        ):
            return "pending"
        return "unavailable"

    async def _run_approval_step(
        self, step: WorkflowStepDef, run: WorkflowRun, result: WorkflowStepResult
    ) -> None:
        """Ask a human, or act on the answer already given.

        Called twice per gate in the normal case: once to ask (the run then
        suspends), and once on resume to read the decision. Both paths run
        the same code because the question is idempotent by (run, step) — a
        restart mid-wait re-enters here and finds the standing question, not
        a second one.
        """
        from robothor.engine.approvals import ApprovalDecision, get_approval

        prompt = _render_template(step.prompt, run.context)
        req = await asyncio.to_thread(get_approval, run.id, step.id, tenant_id=run.tenant_id)
        if req is None or req.is_pending:
            result.status = WorkflowStepStatus.WAITING
            if (
                not _scheduled_for_resume(run)
                and run.user_id == f"service:workflow:{run.workflow_id}"
            ):
                result.tool_output = {"service_role": run.user_role}
            result.output_text = f"Awaiting approval: {prompt}"
            return

        decision = req.status
        if decision == ApprovalDecision.EXPIRED:
            if step.on_timeout == "approve":
                decision = ApprovalDecision.APPROVED
            elif step.on_timeout == "reject":
                decision = ApprovalDecision.REJECTED
            else:
                # Nobody answered and the step did not opt into a default.
                # This IS a failure: the workflow was designed to require a
                # decision and did not get one.
                result.status = WorkflowStepStatus.FAILED
                result.error_message = (
                    f"Approval expired unanswered after {step.approval_timeout_hours}h: {prompt}"
                )
                return

        if decision == ApprovalDecision.APPROVED:
            result.status = WorkflowStepStatus.COMPLETED
            result.output_text = f"Approved by {req.decided_by or 'timeout policy'}"
            result.tool_output = {
                "approved": True,
                "decided_by": req.decided_by,
                "note": req.decision_note,
            }
            return

        # Rejected — route to the declared branch, or stop the run.
        result.output_text = f"Rejected by {req.decided_by or 'timeout policy'}"
        if step.on_reject:
            result.status = WorkflowStepStatus.COMPLETED
            result.condition_branch = step.on_reject
            result.tool_output = {
                "approved": False,
                "decided_by": req.decided_by,
                "note": req.decision_note,
            }
            return

        # No branch declared: the operator said no and there is nowhere else
        # to go. SKIPPED, not FAILED — the step correctly did nothing.
        result.status = WorkflowStepStatus.SKIPPED
        result.tool_output = {
            "approved": False,
            "decided_by": req.decided_by,
            "note": req.decision_note,
            "approval_rejected": {
                "decided_by": req.decided_by or "timeout policy",
                "note": req.decision_note or "",
            },
        }

    def _approval_detail(self, step: WorkflowStepDef, run: WorkflowRun) -> str:
        """What the operator sees under the question.

        Snapshotted at ask time rather than re-derived on read: the run's
        context keeps moving, and showing a decision screen built from later
        state asks a different question than the one that was posed.
        """
        lines = [f"Workflow: {run.workflow_id}", f"Run: {run.id}", f"Step: {step.id}"]
        prior = [
            f"  {sid}: {(info.get('output_text') or '')[:200]}"
            for sid, info in list(run.context.get("steps", {}).items())[-3:]
            if isinstance(info, dict)
        ]
        if prior:
            lines.append("Recent steps:")
            lines.extend(prior)
        lines.append(
            f"Decide with: robothor workflow approve {run.id} --step {step.id}"
            f"  (or reject).  Expires in {step.approval_timeout_hours}h "
            f"→ {step.on_timeout}."
        )
        return "\n".join(lines)

    def start_approval_driver(self) -> None:
        """Keep one tracked driver off the watchdog heartbeat path."""
        from robothor.engine.task_registry import get_task_registry

        if self._approval_driver is None or self._approval_driver.done():
            self._approval_driver = get_task_registry().spawn(
                self.drive_approvals(), name="workflow-approval-driver"
            )

    async def drive_approvals(self) -> dict[str, int]:
        """One sweep: expire what ran out of time, resume what was decided.

        This is the half that makes the feature real. Without a driver the
        decision lands in a table nobody reads, and the run stays suspended
        forever. A page of earlier decisions must never hide a current one.
        """
        from robothor.engine.approvals import expire_overdue_approvals, list_decided_approvals

        counts = {"expired": 0, "resumed": 0, "unresumable": 0}
        try:
            expired = await asyncio.to_thread(
                expire_overdue_approvals, tenant_id=self.config.tenant_id
            )
            counts["expired"] = len(expired)
        except Exception as e:
            logger.warning("Approval expiry sweep failed: %s", e)

        try:
            decided = await asyncio.to_thread(
                list_decided_approvals,
                tenant_id=self.config.tenant_id,
                loaded_workflows=tuple(self._workflows),
            )
        except Exception as e:
            logger.warning("Approval resume sweep failed: %s", e)
            return counts

        for req in decided:
            try:
                # Another driver can finish the run after selection.
                resumed = await self.resume_run(req.run_id)
                if resumed is not None:
                    counts["resumed"] += 1
                else:
                    counts["unresumable"] += 1
            except Exception as e:
                counts["unresumable"] += 1
                logger.error(
                    "Failed to resume run %s after approval %s: %s", req.run_id, req.status, e
                )

        if counts["expired"] or counts["resumed"]:
            logger.info(
                "Approval sweep: %d expired, %d resumed", counts["expired"], counts["resumed"]
            )
        return counts

    async def _commit_approval_wait(
        self,
        run: WorkflowRun,
        result: WorkflowStepResult,
        approval: tuple[WorkflowStepDef, str, str, int],
    ) -> None:
        """Settle the write before a deadline or shutdown can finalize the run."""
        step = approval[0]
        write = asyncio.create_task(
            asyncio.to_thread(self._persist_step, run, result, approval=approval)
        )
        try:
            req = await asyncio.shield(write)
        except asyncio.CancelledError:
            # Cancelling the await does not stop the database transaction.
            # Even a second cancellation must not close an unverified wait.
            run.approval_checkpoint_unverified = True
            try:
                req = await asyncio.shield(write)
            except _UncertainApprovalCheckpointError as lost:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(2):
                        await self._recover_wait(run, lost)
            except Exception:
                run.approval_checkpoint_unverified = False
                logger.warning("Approval write failed during cancellation for %s", run.id)
            else:
                run.status = RunStatus.AWAITING_APPROVAL
                run.approval_checkpoint_unverified = False
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(2):
                        await self._notify_pending(run, step, req)
            raise

        run.status = RunStatus.AWAITING_APPROVAL
        logger.info("Workflow suspended at step %s (run=%s)", _sanitize(step.id), run.id)
        await self._notify_pending(run, step, req)

    async def _finish_run(
        self, run: WorkflowRun, uncertain_wait: _UncertainApprovalCheckpointError | None
    ) -> bool:
        """Keep normal completion hooks on their owning loop. Reconcile an uncertain wait first."""
        if uncertain_wait is None:
            self._persist_run_end(run)
            return True
        if await asyncio.to_thread(self._persist_run_end, run, uncertain_wait=uncertain_wait):
            return True
        await self._recover_wait(run, uncertain_wait)
        return False

    async def _recover_wait(
        self, run: WorkflowRun, lost: _UncertainApprovalCheckpointError
    ) -> None:
        if await asyncio.to_thread(self._reconcile_uncertain_wait, run, lost):
            await self._notify_pending(run, lost.step, lost.request)

    async def _notify_pending(
        self, run: WorkflowRun, step: WorkflowStepDef, req: ApprovalRequest | None
    ) -> None:
        from robothor.engine.approvals import get_approval

        if req is None or not req.newly_created:
            return
        try:
            current = await asyncio.to_thread(
                get_approval, run.id, step.id, tenant_id=run.tenant_id
            )
            if current is not None and current.id == req.id and current.is_pending:
                await self._notify_approval_request(run, step, current)
        except Exception as e:
            # A failed notice cannot change the recorded decision point.
            logger.warning("Approval notice unavailable for run %s: %s", run.id, type(e).__name__)

    async def _notify_approval_request(
        self, run: WorkflowRun, step: WorkflowStepDef, req: Any
    ) -> None:
        """Tell the operator a decision is waiting — two channels, both best-effort.

        Same two-channel shape as ``_notify_run_failure``: an immediate page
        plus a durable CRM notification, because a question only Telegram
        knows about is lost the moment Telegram is down, and this one blocks
        a workflow until it is answered.
        """
        try:
            from robothor.engine.alerts import alert
            from robothor.engine.task_registry import get_task_registry

            get_task_registry().spawn(
                alert(
                    # "critical", not "warning": only critical is in
                    # _PAGE_LEVELS, and everything else becomes a row in the
                    # same table the escalation below already writes to. This
                    # call and that one were documented as independent
                    # channels while being one channel, so a workflow blocked
                    # on a human never interrupted the human.
                    "critical",
                    f"Approval needed: {run.workflow_id}",
                    f"{req.prompt}\n\n{req.detail}",
                    tenant_id=getattr(run, "tenant_id", ""),
                ),
                name=f"workflow-approval-alert:{run.workflow_id}",
            )
        except Exception as e:
            logger.error("Failed to spawn approval alert for %s: %s", _sanitize(run.workflow_id), e)

        try:
            from robothor.crm import dal

            await asyncio.to_thread(
                dal.send_notification,
                tenant_id=run.tenant_id,
                from_agent="engine",
                to_agent="main",
                notification_type="escalation",
                subject=f"Approval needed: {run.workflow_id}",
                body=f"{req.prompt}\n\n{req.detail}",
                metadata={
                    "kind": "workflow_approval",
                    "workflow_id": run.workflow_id,
                    "run_id": run.id,
                    "step_id": step.id,
                    "expires_at": req.expires_at.isoformat() if req.expires_at else None,
                },
            )
        except Exception as e:
            logger.error(
                "Failed to record approval notification for %s: %s",
                _sanitize(run.workflow_id),
                e,
            )

    # ── Persistence ────────────────────────────────────────────────────

    def _persist_run_start(self, run: WorkflowRun, wf: WorkflowDef) -> bool:
        """Record workflow run start in DB and report confirmed persistence."""
        try:
            from robothor.db.connection import get_connection

            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    """INSERT INTO workflow_runs
                       (id, tenant_id, workflow_id, trigger_type, trigger_detail,
                        correlation_id, status, steps_total, started_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        run.id,
                        run.tenant_id,
                        run.workflow_id,
                        run.trigger_type,
                        _safe_workflow_data(run.trigger_detail, related=run.context),
                        run.correlation_id,
                        run.status.value,
                        len(wf.steps),
                        run.started_at,
                    ),
                )
                conn.commit()
                return True
        except Exception as e:
            logger.warning(
                "Failed to persist workflow run start: workflow=%s run=%s: %s",
                _sanitize(wf.id),
                _sanitize(run.id),
                type(e).__name__,
            )
            return False

    def _mark_run_running(self, run: WorkflowRun) -> None:
        """The run holds its slot: it starts now, in memory and in the DB."""
        run.status = RunStatus.RUNNING
        run.started_at = datetime.now(UTC)
        try:
            from robothor.db.connection import get_connection

            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    "UPDATE workflow_runs SET status = %s, started_at = %s WHERE id = %s",
                    (run.status.value, run.started_at, run.id),
                )
                conn.commit()
        except Exception as e:
            logger.warning("Failed to mark workflow run running: %s", e)

    def _reconcile_uncertain_wait(
        self, run: WorkflowRun, lost: _UncertainApprovalCheckpointError
    ) -> bool:
        """Report a durable wait if it can now be read; otherwise retain uncertainty.

        A lost acknowledgement can outlast the first verification read. The
        guarded finalizer refuses to overwrite a matching committed wait, so
        check that ledger again before returning a failed in-memory run.
        """
        from robothor.engine.approvals import get_approval

        try:
            step_id = lost.step_id
            state = self._load_suspended_run(run.id)
            req = get_approval(run.id, step_id, tenant_id=run.tenant_id) if state else None
            if (
                state is not None
                and state[1] == step_id
                and req is not None
                and req.id == lost.request.id
                and state[0].tenant_id == run.tenant_id
                and state[0].workflow_id == run.workflow_id
                and any(
                    result.step_id == step_id
                    and result.started_at == lost.started_at
                    and result.status == WorkflowStepStatus.WAITING
                    for result in state[0].step_results
                )
            ):
                run.status = RunStatus.AWAITING_APPROVAL
                run.context = state[0].context
                run.error_message = None
                run.completed_at = None
                run.duration_ms = 0
                run.approval_checkpoint_unverified = False
                return True
        except Exception as e:
            logger.warning("Could not reconcile approval checkpoint for %s: %s", run.id, e)
        run.approval_checkpoint_unverified = True
        run.completed_at = None
        run.duration_ms = 0
        return False

    def _persist_run_end(
        self, run: WorkflowRun, *, uncertain_wait: _UncertainApprovalCheckpointError | None = None
    ) -> bool:
        """Update workflow run with final status."""
        try:
            from robothor.db.connection import get_connection

            completed, failed, skipped = run.step_counts()
            desired_context = _run_context_json(run)
            saved_context = json.loads(desired_context) if uncertain_wait is not None else None
            if uncertain_wait is not None:
                assert saved_context is not None
                step_state = saved_context.get("steps", {}).get(uncertain_wait.step_id)
                if isinstance(step_state, dict):
                    step_state.update(
                        status=WorkflowStepStatus.FAILED.value,
                        output_text="approval checkpoint not persisted",
                    )
                saved_context.pop("_resume_step", None)
                failed += 1

            sql = """UPDATE workflow_runs AS r
                     SET status = %s, completed_at = %s, duration_ms = %s,
                         steps_completed = %s, steps_failed = %s, steps_skipped = %s,
                         error_message = %s, context = %s
                     WHERE r.id = %s"""
            params: list[Any] = [
                run.status.value,
                run.completed_at,
                # A long approval wait can exceed the nullable int4 duration.
                # Keep both exact timestamps and the terminal state in that case.
                run.duration_ms if -(2**31) <= run.duration_ms < 2**31 else None,
                completed,
                failed,
                skipped,
                _safe_workflow_data(run.error_message, related=run.context),
                json.dumps(saved_context) if saved_context is not None else desired_context,
                run.id,
            ]
            if uncertain_wait is not None:
                # A completed wait can already belong to the next worker.
                # Its exact step attempt survives pickup and a later gate.
                # Never write through that receipt, even if the run is running again.
                sql += """ AND r.status = 'running' AND r.tenant_id = %s AND r.workflow_id = %s
                    AND NOT EXISTS (
                      SELECT 1 FROM workflow_run_steps s
                      WHERE s.run_id = r.id AND s.step_id = %s
                        AND s.started_at = %s AND s.status = 'waiting'
                    )"""
                params.extend(
                    [
                        run.tenant_id,
                        run.workflow_id,
                        uncertain_wait.step_id,
                        uncertain_wait.started_at,
                    ]
                )

            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(sql, tuple(params))
                written = bool(cur.rowcount)
                if written and uncertain_wait is not None:
                    cur.execute(
                        """UPDATE workflow_run_steps
                           SET status = 'failed', completed_at = %s,
                               error_message = 'approval checkpoint not persisted'
                           WHERE run_id = %s AND step_id = %s AND started_at = %s
                             AND status = 'running'""",
                        (
                            run.completed_at,
                            run.id,
                            uncertain_wait.step_id,
                            uncertain_wait.started_at,
                        ),
                    )
                if (
                    written
                    and run.status
                    in (
                        RunStatus.COMPLETED,
                        RunStatus.FAILED,
                        RunStatus.TIMEOUT,
                        RunStatus.CANCELLED,
                    )
                    and _scheduled_for_resume(run)
                ):
                    # Commit terminal status and unfinished direct-tool intent
                    # together. A late result cannot turn uncertainty into
                    # success after its workflow has stopped.
                    cur.execute(
                        "UPDATE agent_runtime_effects SET "
                        "state=CASE WHEN state='prepared' THEN 'not_applied' ELSE 'uncertain' END, "
                        "version=version+1, updated_at=now() "
                        "WHERE tenant_id=%s AND principal_id=%s AND request_id=%s "
                        "AND run_id=%s AND agent_id=%s "
                        "AND state IN ('prepared','dispatching')",
                        (
                            run.tenant_id,
                            run.user_id,
                            run.id,
                            run.id,
                            f"workflow:{run.workflow_id}",
                        ),
                    )
                conn.commit()
            if written and uncertain_wait is not None:
                assert saved_context is not None
                run.context = saved_context
                for result in run.step_results:
                    if (
                        result.step_id == uncertain_wait.step_id
                        and result.started_at == uncertain_wait.started_at
                    ):
                        result.status = WorkflowStepStatus.FAILED
                        result.error_message = "approval checkpoint not persisted"
            return written
        except Exception as e:
            logger.warning("Failed to persist workflow run end: %s", e)
            return False

    def _persist_step_start(
        self, run: WorkflowRun, result: WorkflowStepResult, *, redispatch: bool = False
    ) -> None:
        """Write the step's row the moment it is dispatched, as ``running``.

        The row used to be written only when a step FINISHED. A step that never
        returned therefore left no trace at all: every timed-out
        ``email-pipeline`` run in the 2026-09-13 diagnosis read ``steps 0/2``
        with zero rows in ``workflow_run_steps``, so "the workflow never
        started" and "step 1 has been running for fifteen minutes" were the
        same observation. Writing on dispatch is what makes the in-flight step
        — and how long it has been in flight — readable while it is still
        happening.
        """
        # A row still ``running`` for THIS step means the previous attempt
        # failed and the retry loop is going round again. Close it before
        # laying down the new one, or the final UPDATE (which matches on
        # status) would stamp every attempt with the last attempt's outcome.
        #
        # Only on a REDISPATCH: on a first dispatch there is nothing to
        # supersede, and issuing it anyway doubled the statement count for
        # every step of every workflow to match zero rows.
        if redispatch:
            self._close_running_steps(
                run,
                WorkflowStepStatus.FAILED,
                "superseded by a retry of the same step",
                step_id=result.step_id,
            )
        try:
            from robothor.db.connection import get_connection

            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    """INSERT INTO workflow_run_steps
                       (run_id, step_id, step_type, status, started_at,
                        tool_name, tool_input)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (
                        run.id,
                        result.step_id,
                        result.step_type.value,
                        WorkflowStepStatus.RUNNING.value,
                        result.started_at,
                        result.tool_name,
                        _stored_tool_input(result, context=run.context),
                    ),
                )
                conn.commit()
        except Exception as e:
            logger.warning("Failed to persist workflow step start: %s", e)

    def _close_orphan_steps(self, run: WorkflowRun, error_message: str) -> None:
        """Close out rows left ``running`` when the run itself ended.

        A row stuck in ``running`` forever is the immortal-orphan shape the
        run-level finalizer already exists to prevent (29 of them, oldest 171
        days, in the 2026-08 diagnosis) — one table down. The step that was in
        flight when the budget expired is exactly the evidence this change is
        for, so it is stamped ``timeout``, not deleted.
        """
        self._close_running_steps(run, WorkflowStepStatus.TIMEOUT, error_message)

    def _close_running_steps(
        self,
        run: WorkflowRun,
        status: WorkflowStepStatus,
        error_message: str,
        step_id: str = "",
    ) -> None:
        """Stamp this run's ``running`` step rows with a terminal status."""
        try:
            from robothor.db.connection import get_connection

            params: list[Any] = [
                status.value,
                datetime.now(UTC),
                _safe_workflow_data(error_message, related=run.context),
                run.id,
                WorkflowStepStatus.RUNNING.value,
            ]
            sql = """UPDATE workflow_run_steps
                     SET status = %s, completed_at = %s, error_message = %s
                     WHERE run_id = %s AND status = %s"""
            if step_id:
                sql += " AND step_id = %s"
                params.append(step_id)

            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(sql, tuple(params))
                conn.commit()
        except Exception as e:
            logger.warning("Failed to close running workflow steps: %s", e)

    def _persist_step(
        self,
        run: WorkflowRun,
        result: WorkflowStepResult,
        *,
        approval: tuple[WorkflowStepDef, str, str, int] | None = None,
    ) -> ApprovalRequest | None:
        """Record a workflow step result in DB.

        Updates the ``running`` row ``_persist_step_start`` laid down, and
        falls back to an INSERT when there is none — the parallel *container*
        result is assembled by the fan-out rather than dispatched as a single
        step, and a resumed run's approval step is finalized by an engine that
        never started it.
        """
        if result.status == WorkflowStepStatus.FAILED:
            _log_step_failure(run, result)
        approval_req = None
        commit_attempted = False
        try:
            from robothor.db.connection import get_connection

            saved = _safe_step_data(
                {
                    "tool_output": result.tool_output,
                    "output_text": result.output_text,
                    "error_message": result.error_message,
                },
                related=(
                    run.context,
                    {"tool_name": result.tool_name, "tool_input": result.tool_input},
                ),
            )
            output = _capped_json(saved["tool_output"]) if result.tool_output else None
            text = saved["output_text"][:2000] if result.output_text else None

            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    """UPDATE workflow_run_steps
                       SET status = %s, agent_run_id = %s, tool_output = %s,
                           condition_branch = %s, output_text = %s,
                           error_message = %s, duration_ms = %s, completed_at = %s
                       WHERE run_id = %s AND step_id = %s AND status = %s""",
                    (
                        result.status.value,
                        result.agent_run_id,
                        output,
                        result.condition_branch,
                        text,
                        saved["error_message"],
                        result.duration_ms,
                        result.completed_at,
                        run.id,
                        result.step_id,
                        WorkflowStepStatus.RUNNING.value,
                    ),
                )
                if not cur.rowcount:
                    cur.execute(
                        """INSERT INTO workflow_run_steps
                           (run_id, step_id, step_type, status,
                            agent_id, agent_run_id, tool_name,
                            tool_input, tool_output,
                            condition_branch, output_text,
                            error_message, duration_ms,
                            started_at, completed_at)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (
                            run.id,
                            result.step_id,
                            result.step_type.value,
                            result.status.value,
                            None,
                            result.agent_run_id,
                            result.tool_name,
                            _stored_tool_input(result, context=run.context),
                            output,
                            result.condition_branch,
                            text,
                            saved["error_message"],
                            result.duration_ms,
                            result.started_at,
                            result.completed_at,
                        ),
                    )
                if result.status == WorkflowStepStatus.WAITING:
                    if approval is None:
                        raise RuntimeError("Waiting workflow step has no approval request")
                    from robothor.engine.approvals import request_approval_in_transaction

                    step, prompt, detail, timeout_hours = approval
                    approval_req = request_approval_in_transaction(
                        cur,
                        run_id=run.id,
                        workflow_id=run.workflow_id,
                        step_id=step.id,
                        prompt=prompt,
                        detail=detail,
                        timeout_hours=timeout_hours,
                        tenant_id=run.tenant_id,
                    )
                    cur.execute(
                        """UPDATE workflow_runs SET status = %s, context = %s, resume_dispatched = FALSE,
                                  steps_completed = %s, steps_failed = %s, steps_skipped = %s
                           WHERE id = %s AND status IN ('running', 'awaiting_approval')""",
                        (
                            RunStatus.AWAITING_APPROVAL.value,
                            _run_context_json(run),
                            *run.step_counts(),
                            run.id,
                        ),
                    )
                    if cur.rowcount != 1:
                        raise RuntimeError("Waiting workflow run has no durable checkpoint")
                commit_attempted = True
                conn.commit()
                return approval_req
        except Exception as e:
            logger.warning("Failed to persist workflow step: %s", e)
            if result.status == WorkflowStepStatus.WAITING:
                if approval_req is not None and self._waiting_checkpoint_committed(
                    run, result, approval_req
                ):
                    return approval_req
                if commit_attempted and approval is not None and approval_req is not None:
                    raise _UncertainApprovalCheckpointError(
                        result, approval[0], approval_req
                    ) from e
                # The waiting checkpoint rolled back, but step dispatch was
                # recorded earlier. Do not leave a failed run with a running
                # gate or a resume point that never became durable.
                self._close_running_steps(
                    run,
                    WorkflowStepStatus.FAILED,
                    "approval checkpoint not persisted",
                    step_id=result.step_id,
                )
                result.status = WorkflowStepStatus.FAILED
                result.error_message = "approval checkpoint not persisted"
                step_state = run.context.get("steps", {}).get(result.step_id)
                if isinstance(step_state, dict):
                    step_state.update(status=result.status.value, output_text=result.error_message)
                run.context.pop("_resume_step", None)
                raise
            return None

    @staticmethod
    def _waiting_checkpoint_committed(
        run: WorkflowRun, result: WorkflowStepResult, req: ApprovalRequest
    ) -> bool:
        """Accept a lost commit acknowledgement only with a matching ledger read."""
        from robothor.db.connection import get_connection

        try:
            with get_connection(read_only=True) as conn:
                cur = conn.cursor()
                cur.execute(
                    """SELECT r.status, r.context, r.steps_completed, r.steps_failed,
                              r.steps_skipped, s.status, a.id, a.prompt, a.detail,
                              a.expires_at
                       FROM workflow_runs r
                       JOIN workflow_run_steps s ON s.run_id = r.id
                       JOIN workflow_approvals a ON a.run_id = r.id AND a.step_id = s.step_id
                       WHERE r.id = %s AND r.tenant_id = %s AND r.workflow_id = %s
                         AND s.step_id = %s AND s.started_at = %s
                         AND a.tenant_id = %s AND a.workflow_id = %s""",
                    (
                        run.id,
                        run.tenant_id,
                        run.workflow_id,
                        result.step_id,
                        result.started_at,
                        run.tenant_id,
                        run.workflow_id,
                    ),
                )
                row = cur.fetchone()
            if row is None:
                return False
            expected_context = json.loads(_run_context_json(run))
            expected_counts = run.step_counts()
            return (
                row[0] == RunStatus.AWAITING_APPROVAL.value
                and row[1] == expected_context
                and tuple(row[2:5]) == expected_counts
                and row[5] == WorkflowStepStatus.WAITING.value
                and str(row[6]) == req.id
                and row[7:10] == (req.prompt, req.detail, req.expires_at)
            )
        except Exception as e:
            logger.warning("Could not verify waiting checkpoint: %s", type(e).__name__)
            return False


def _log_step_failure(run: WorkflowRun, result: WorkflowStepResult) -> None:
    """One ``event=workflow_step_failed`` line with the step's redacted error.

    A workflow run has no trace of its own, so the line names its tenant only.
    """
    from robothor.engine.log_fields import kv_line, scope_fields, short_reason

    with contextlib.suppress(Exception):
        logger.warning(
            "%s",
            kv_line(
                "workflow_step_failed",
                workflow=run.workflow_id,
                run_id=run.id,
                step=result.step_id,
                step_type=getattr(result.step_type, "value", result.step_type),
                tool=result.tool_name,
                duration_ms=result.duration_ms,
                reason=short_reason(result.error_message),
                **scope_fields(run.tenant_id),
            ),
        )


def _safe_workflow_data(value: Any, *, related: Any = None) -> Any:
    """Use both credential names and value patterns on stored and displayed data."""
    from robothor.engine.guardrails import redact_secrets
    from robothor.secrets.redaction import redact_checkpoint_data

    data = _jsonb_safe(value)
    return redact_checkpoint_data(redact_secrets(data), related=(related, data))


def _safe_step_data(step: dict[str, Any], *, related: Any = None) -> dict[str, Any]:
    """Keep the text rendering from duplicating a credential in a result."""
    return _finish_step_data(step, _safe_workflow_data(step, related=related))


def _finish_step_data(step: dict[str, Any], clean: dict[str, Any]) -> dict[str, Any]:
    from robothor.secrets.redaction import redact_tool_arguments

    if clean.get("tool_input") is not None:
        clean["tool_input"] = redact_tool_arguments(
            step.get("tool_name") or "", clean["tool_input"]
        )
    if clean.get("tool_output") != step.get("tool_output") and step.get("output_text"):
        clean["output_text"] = str(clean["tool_output"])
    return clean


def _safe_checkpoint(context: dict[str, Any], *, related: Any = None) -> dict[str, Any]:
    """Scrub event and step echoes together, keeping restart bookkeeping independent."""
    data = _jsonb_safe(context)
    # A short word in a password field can also occur by chance in an opaque
    # owner token, definition hash, step id or enum. Redact the control fields
    # separately so the next engine can still claim and close the held run.
    controls = {
        key: data.pop(key)
        for key in (
            "_resume",
            "_resume_cursor",
            "_resume_results",
            "_resume_parallel",
            IN_FLIGHT_STEP_KEY,
            DISPATCHED_STEPS_KEY,
            "_resume_step",
        )
        if key in data
    }
    clean: dict[str, Any] = _safe_workflow_data(data, related=related)
    if isinstance(data.get("steps"), dict) and isinstance(clean.get("steps"), dict):
        for key, original in data["steps"].items():
            saved = clean["steps"].get(key)
            if isinstance(original, dict) and isinstance(saved, dict):
                _finish_step_data(original, saved)
    safe_controls = _safe_workflow_data(controls)
    if clean != data or safe_controls != controls:
        clean["_checkpoint_redacted"] = True
    clean.update(safe_controls)
    return clean


def _run_context_json(run: WorkflowRun) -> str:
    """Never truncate persisted state that a resumed workflow depends on."""
    inputs = [
        {"tool_name": step.tool_name, "tool_input": step.tool_input}
        for step in run.step_results
        if step.tool_input
    ]
    return json.dumps(
        _safe_checkpoint(run.context, related=inputs), default=_jsonb_default, allow_nan=False
    )


def _scheduled_for_resume(run: WorkflowRun) -> bool:
    """Only local hook and cron runs. A fleet schedule handles its own admission."""
    return run.trigger_type in {"hook", "cron"} and not (run.trigger_detail or "").startswith(
        "fleet:"
    )


def _event_fields(step: WorkflowStepDef) -> set[str] | None:
    """The event's fields the step's arguments are filled in from ("" for the whole
    event), or None when something else goes into them.

    An earlier step's output may be a model's wording, which differs when the
    same work is done again: such a call is not known by its event.
    """
    fields: set[str] = set()
    for value in (step.tool_args or {}).values():
        for expr in _TEMPLATE_RE.findall(value) if isinstance(value, str) else ():
            try:
                nodes = list(_ast.walk(_ast.parse(expr, mode="eval")))
            except SyntaxError:
                return None
            named = {id(n.value): n.attr for n in nodes if isinstance(n, _ast.Attribute)}
            for node in nodes:
                if not isinstance(node, _ast.Name) or node.id in _SAFE_FUNCS:
                    continue
                if node.id != "event":
                    return None
                fields.add(named.get(id(node), ""))
    return fields


def _event_call(step: WorkflowStepDef, run: WorkflowRun) -> tuple[str, str] | None:
    """The event the step's call is made for, and what the call says apart from
    naming that event: another event that says the same of the same record asks
    for the same work. "" when it names no record. None: not known by its event.
    """
    identity, fields = _event_identity(run), _event_fields(step)
    if not identity or fields is None:
        return None
    if fields <= {"id", "delivery_id", "type", "stream"}:
        return identity, ""
    unnamed = {"event": {**run.context["event"], "id": "", "delivery_id": ""}}
    args = {
        k: _render_template(v, unnamed) if isinstance(v, str) else v
        for k, v in (step.tool_args or {}).items()
    }
    # Compared only with the same step's own: the order its author wrote is enough,
    # and sorting would refuse a mapping whose keys are not all text.
    return identity, json.dumps(args, default=str)


def _event_identity(run: WorkflowRun) -> str:
    """What tells this run's event from every other one; "" when nothing does.

    The sender's delivery id survives a redelivery. An event from inside Genus
    carries none and is known by the stream entry it was taken from. A webhook's
    event without one has no identity: its sender's retry is a new entry.
    """
    from robothor.engine.workflow_backlog import EVENT_ENTRY

    if run.trigger_type != "hook":
        return ""
    event = run.context.get("event")
    delivery = event.get("delivery_id") if isinstance(event, dict) else None
    for kind, value in (("delivery", delivery), ("entry", run.context.get(EVENT_ENTRY))):
        if isinstance(value, str) and value.strip():
            return f"{kind}:{value.strip()}"
    return ""


def _begin_approval_evidence(run: WorkflowRun, wf: WorkflowDef) -> None:
    """Use the definition selected on admission, which can change in the queue."""
    if any(s.type == WorkflowStepType.APPROVAL for s in wf.steps):
        run.context["_resume"] = (
            {"service_role": run.user_role}
            if _scheduled_for_resume(run) and run.user_id == f"service:workflow:{run.workflow_id}"
            else {"resumable": False}
        )


def _evidence_marker(run: WorkflowRun) -> dict[str, Any] | None:
    """Every approval workflow records the sources it used."""
    return run.context.get("_resume")


def _saved_service_role(marker: Any) -> str:
    """Current permissions still apply when the tool runs."""
    from robothor.auth.tokens import HUMAN_ROLES

    if not isinstance(marker, dict) or marker.get("resumable") is False:
        return ""
    role = marker.get("service_role")
    if (
        not isinstance(role, str)
        or not role.strip()
        or role.strip().lower() in HUMAN_ROLES | {"guest"}
    ):
        return ""
    return role


def _local_only_resume(run: WorkflowRun, wf: WorkflowDef, step_id: str) -> bool:
    """Without a service role only sequential, in-process work may finish."""
    if _scheduled_for_resume(run) and "_resume" in run.context:
        return False
    for index, step in enumerate(wf.steps):
        if step.id != step_id:
            continue
        if step.type != WorkflowStepType.APPROVAL or step.on_reject or step.next:
            return False
        return all(
            remaining.type in (WorkflowStepType.TRANSFORM, WorkflowStepType.NOOP)
            and not remaining.next
            for remaining in wf.steps[index + 1 :]
        )
    return False
