"""Lightweight ``type: llm`` and ``type: classify`` workflow step runners.

Executes single-shot LLM completion or structured classification directly via
:func:`robothor.engine.pooled_completion.acompletion` without spinning up a
full agent loop, tool registry, or session transcript.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from robothor.engine import workflow_budget
from robothor.engine.json_utils import parse_llm_json
from robothor.engine.llm_client import chain_with_last_resort, short_answer_kwargs
from robothor.engine.model_tiers import resolve_tier_model
from robothor.engine.models import WorkflowStepDef, WorkflowStepResult, WorkflowStepStatus
from robothor.engine.pooled_completion import acompletion as pooled_acompletion

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

logger = logging.getLogger(__name__)


def _resolve_step_chain(step: WorkflowStepDef, manifest_dir: Path | str | None = None) -> list[str]:
    """Resolve the model fallback chain for a lightweight workflow step."""
    from robothor.engine.config import fleet_model_chain

    fleet_chain = fleet_model_chain(manifest_dir) if manifest_dir is not None else []
    fallback = fleet_chain[0] if fleet_chain else ""
    primary = resolve_tier_model(
        "fast",
        manifest_dir=manifest_dir,
        explicit=step.model,
        fallback=fallback,
    )
    if not primary:
        fleet_chain = fleet_chain or fleet_model_chain()
        primary = fleet_chain[0] if fleet_chain else ""
    if not primary:
        raise RuntimeError(
            f"step {step.id!r}: no model configured (set step.model or models.tiers.fast)"
        )
    return chain_with_last_resort(primary)


def _extract_content(response: Any) -> str:
    choices = getattr(response, "choices", None) or []
    if not choices:
        return ""
    msg = getattr(choices[0], "message", None)
    content = getattr(msg, "content", None) if msg is not None else None
    return (content or "").strip()


async def _call_chain(
    chain: list[str],
    messages: list[dict[str, str]],
    *,
    temperature: float,
    max_tokens: int,
    response_format: dict[str, Any] | None = None,
) -> str:
    last_error: Exception | None = None
    for model in chain:
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            **short_answer_kwargs(model, max_tokens),
        }
        if response_format is not None:
            kwargs["response_format"] = response_format
        timeout = workflow_budget.bound_call_timeout(60.0, model)
        if timeout is not None:
            kwargs["timeout"] = timeout
        try:
            coro = pooled_acompletion(**kwargs)
            response = await (
                asyncio.wait_for(coro, timeout=timeout) if timeout is not None else coro
            )
            content = _extract_content(response)
            if content:
                return content
            last_error = RuntimeError(f"empty completion from {model}")
        except workflow_budget.WorkflowDeadlineError:
            raise
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            logger.warning("workflow llm step model %s failed: %s", model, exc)
    raise RuntimeError(f"all models failed for workflow step: {last_error}")


async def run_llm_step(
    step: WorkflowStepDef,
    context: dict[str, Any],
    result: WorkflowStepResult,
    render: Callable[[str, dict[str, Any]], str],
    *,
    manifest_dir: Path | str | None = None,
) -> None:
    """Execute a lightweight ``type: llm`` workflow step."""
    prompt = render(step.prompt, context)
    messages: list[dict[str, str]] = []
    if step.system_prompt:
        messages.append({"role": "system", "content": render(step.system_prompt, context)})
    messages.append({"role": "user", "content": prompt})

    response_format: dict[str, Any] | None = None
    if step.output_schema:
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": f"workflow_{step.id}",
                "strict": False,
                "schema": step.output_schema,
            },
        }

    chain = _resolve_step_chain(step, manifest_dir=manifest_dir)
    content = await _call_chain(
        chain,
        messages,
        temperature=step.temperature,
        max_tokens=step.max_tokens,
        response_format=response_format,
    )
    result.output_text = content
    try:
        parsed = parse_llm_json(content, expect=dict)
    except Exception:  # noqa: BLE001
        parsed = None
    if isinstance(parsed, dict):
        result.tool_output = parsed
    elif step.output_schema:
        raise ValueError(f"step {step.id!r}: expected JSON matching output_schema, got plain text")
    result.status = WorkflowStepStatus.COMPLETED


async def run_classify_step(
    step: WorkflowStepDef,
    context: dict[str, Any],
    result: WorkflowStepResult,
    render: Callable[[str, dict[str, Any]], str],
    *,
    manifest_dir: Path | str | None = None,
) -> None:
    """Execute a lightweight ``type: classify`` workflow step."""
    prompt = render(step.prompt, context)
    allowed = [c.strip() for c in step.categories if c and c.strip()]
    if not allowed:
        raise ValueError(f"step {step.id!r}: classify step requires non-empty categories")
    canonical = {c.lower(): c for c in allowed}

    sys_parts = [
        step.system_prompt.strip() if step.system_prompt else "",
        (
            "Classify the input into exactly one of these categories: "
            + ", ".join(allowed)
            + '. Respond with a JSON object: {"category": "<category>", '
            '"confidence": <0.0-1.0>, "reasoning": "<brief reason>"}.'
        ),
    ]
    system_msg = "\n\n".join(p for p in sys_parts if p)
    messages = [
        {"role": "system", "content": render(system_msg, context)},
        {"role": "user", "content": prompt},
    ]

    chain = _resolve_step_chain(step, manifest_dir=manifest_dir)
    content = await _call_chain(
        chain,
        messages,
        temperature=step.temperature,
        max_tokens=step.max_tokens,
        response_format={"type": "json_object"},
    )
    try:
        parsed = parse_llm_json(content, expect=dict)
    except Exception:  # noqa: BLE001
        parsed = None
    if not isinstance(parsed, dict):
        raise ValueError(f"step {step.id!r}: classify response was not valid JSON")
    raw_cat = str(parsed.get("category") or "").strip()
    matched = canonical.get(raw_cat.lower())
    if matched is None:
        raise ValueError(
            f"step {step.id!r}: category {raw_cat!r} is not in allowed categories {allowed}"
        )
    confidence = parsed.get("confidence", 1.0)
    try:
        conf_val = max(0.0, min(1.0, float(confidence)))
    except (TypeError, ValueError):
        conf_val = 1.0
    reasoning = str(parsed.get("reasoning") or "").strip()

    result.output_text = matched
    result.tool_output = {
        "category": matched,
        "confidence": conf_val,
        "reasoning": reasoning,
    }
    result.status = WorkflowStepStatus.COMPLETED
